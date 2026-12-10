import main


def test_cache_key_normalization():
    a = main.llm_cache_key("Алфавит   Хангыль", "chat")
    b = main.llm_cache_key("алфавит хангыль", "chat")
    assert a == b


def test_cache_key_separates_modes():
    assert main.llm_cache_key("кофе", "translate") != main.llm_cache_key("кофе", "chat")


def test_cache_key_separates_prompts():
    assert main.llm_cache_key("кофе") != main.llm_cache_key("вода")
