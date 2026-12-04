import main


def test_parse_dialog_reply_full():
    raw = "커피 주세요?\n🇷🇺 Кофе, пожалуйста?\n💡 Лучше: 커피 주세요."
    kr, ru, corr = main.parse_dialog_reply(raw)
    assert kr == "커피 주세요?"
    assert ru.startswith("🇷🇺")
    assert corr.startswith("💡")


def test_parse_dialog_reply_no_corr():
    kr, ru, corr = main.parse_dialog_reply("안녕하세요!\n🇷🇺 Здравствуйте!")
    assert kr == "안녕하세요!"
    assert corr == ""


def test_parse_dialog_reply_empty():
    assert main.parse_dialog_reply("") == ("", "", "")


def test_system_prompt_contains_roles():
    sc = main.DIALOG_SCENARIOS["cafe"]
    p = main.dialog_system_prompt(sc)
    assert sc["bot_role"] in p
    assert sc["user_role"] in p
