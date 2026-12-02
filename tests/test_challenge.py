from datetime import date

import main


def test_payload_caps_at_goal():
    p = main.challenge_payload(99, date(2026, 12, 3))
    assert p["completed"] == main.CHALLENGE_GOAL
    assert p["points"] == main.CHALLENGE_GOAL * main.CHALLENGE_POINTS_PER_TASK
    assert p["done"] is True


def test_payload_zero():
    p = main.challenge_payload(0, date(2026, 12, 3))
    assert p == {
        "day": "2026-12-03",
        "completed": 0,
        "points": 0,
        "goal": main.CHALLENGE_GOAL,
        "done": False,
    }


def test_payload_negative_clamped():
    assert main.challenge_payload(-3, date(2026, 12, 3))["completed"] == 0
