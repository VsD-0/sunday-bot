from pathlib import Path

import llm_prompts as P
import main


def test_system_prompt_core_rules():
    assert "ТОЛЬКО НА РУССКОМ" in P.SYSTEM_PROMPT
    assert "[TTS]" in P.SYSTEM_PROMPT
    assert "КРИТИЧЕСКОЕ ПРАВИЛО" in P.SYSTEM_PROMPT
    assert main.SYSTEM_PROMPT is P.SYSTEM_PROMPT
    assert main.dialog_system_prompt is P.dialog_system_prompt


def test_dialog_prompt_embeds_scene_and_prefixes():
    sc = main.DIALOG_SCENARIOS["cafe"]
    text = P.dialog_system_prompt(sc)
    assert sc["setting"] in text and sc["bot_role"] in text and sc["user_role"] in text
    assert P.RU_PREFIX in text and P.CORR_PREFIX in text


def test_json_only_contracts():
    # Эти промпты требуют JSON-ответ и явно запрещают markdown
    json_builders = [
        (P.culture_prompt, ("안녕하세요",)),
        (P.examples_prompt, ("물", "вода")),
        (P.relations_prompt, ("물", "вода")),
        (P.wordday_prompt, ("정", "привязанность")),
    ]
    for builder, args in json_builders:
        text = builder(*args)
        assert "JSON" in text and "markdown" in text

    # level_prompt — отдельный контракт: одно число, без JSON
    assert "ОДНИМ числом" in P.level_prompt("물", "вода")
    assert "JSON" not in P.level_prompt("물", "вода")


def test_inline_and_batch_prompts():
    assert "на русский" in P.inline_prompt("물", "ko") and "물" in P.inline_prompt("물", "ko")
    assert "на корейский" in P.inline_prompt("вода", "ru") and "вода" in P.inline_prompt("вода", "ru")
    assert "물, 불" in P.batch_translate_prompt(["물", "불"])


def test_parse_dialog_reply_shared_prefixes():
    kr, ru, corr = main.parse_dialog_reply("안녕\n🇷🇺 Привет\n💡 Лучше: 안녕")
    assert kr == "안녕" and ru == "🇷🇺 Привет" and corr == "💡 Лучше: 안녕"


def test_no_prompt_literals_left_in_main():
    src = Path("main.py").read_text(encoding="utf-8")
    for literal in (
        "Ты — ИИ-репетитор корейского",
        "Верни ТОЛЬКО JSON",
        "Придумай 2-3 простых примера",
        "Оцени сложность корейского слова",
        "Ты — актёр в ролевой игре",
    ):
        assert literal not in src, f"промпт остался в main.py: {literal!r}"
