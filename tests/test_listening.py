import main


def test_options_contain_target_and_four_unique():
    options, correct = main.make_listening_options(
        "Спасибо", ["Здравствуйте", "Извините", "Сколько стоит?", "Я студент", "Спасибо"]
    )
    assert len(options) == 4
    assert len(set(options)) == 4
    assert options[correct] == "Спасибо"
    assert "Спасибо" not in [o for i, o in enumerate(options) if i != correct]


def test_options_pads_when_few_candidates():
    options, correct = main.make_listening_options("Спасибо", ["Здравствуйте"])
    assert len(options) == 4
    assert options[correct] == "Спасибо"


def test_options_empty_candidates():
    options, correct = main.make_listening_options("Спасибо", [])
    assert len(options) == 4
    assert options[correct] == "Спасибо"
