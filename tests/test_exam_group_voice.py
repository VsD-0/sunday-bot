import main
from conftest import FakeMessage, FakeState, run
from core import runtime


def test_exam_finish_renders_certificate(conn, tg):
    conn.fetchval_queue = [None, 0]   # display_name, learned
    conn.fetch_result = []            # streak
    st = FakeState({"pool": [{"word": "물", "translation": "вода"}], "idx": 0,
                    "score": 0.0, "correct": 0, "almost": 0, "wrong": 0})
    m = FakeMessage("вода")
    run(main.exam_answer_handler(m, st))
    assert any("Экзамен завершён" in a for a in m.answers)
    assert m.photos and st._data == {}


def test_finish_group_quiz_writes_stats(conn, tg):
    cid = -555
    runtime.GROUP_QUIZ[cid] = {
        "pool": [], "idx": 0,
        "scores": {1: {"name": "A", "pts": 2}, 2: {"name": "B", "pts": 1}},
    }
    m = FakeMessage("", chat_id=cid, chat_type="group")
    run(main.finish_group_quiz(m, cid))
    assert "Викторина завершена" in m.answers[0] and "🥇 A" in m.answers[0]
    assert any("group_quiz_stats" in q for _, q, _ in conn.queries)
    assert cid not in runtime.GROUP_QUIZ


def test_voice_helpers(tg, conn):
    conn.fetch_result = []
    m = FakeMessage()
    run(main.send_voice_of(m, "물"))
    assert runtime.LAST_VOICE[m.from_user.id] == "물" and m.voices

    empty = FakeMessage()
    runtime.LAST_VOICE.pop(empty.from_user.id, None)
    run(main.voice_repeat(empty, FakeState()))
    assert "нечего повторять" in empty.answers[0]

    rep = FakeMessage()
    run(main.voice_repeat(rep, FakeState({"korean": "물"})))
    assert rep.voices

    nxt = FakeMessage()
    run(main.voice_next(nxt, FakeState()))
    assert "На сегодня всё" in nxt.answers[0]
