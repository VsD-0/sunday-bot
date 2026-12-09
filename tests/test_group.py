import main


def test_group_pool():
    pool = main.group_pool(10)
    assert len(pool) == 10
    assert all(p["word"] and p["translation"] for p in pool)
    assert len({p["word"] for p in pool}) == 10


def test_leaderboard_order_and_medals():
    lines = main.group_leaderboard_lines({1: {"name": "A", "pts": 3}, 2: {"name": "B", "pts": 5}})
    assert lines[0].startswith("🥇") and "B" in lines[0]
    assert lines[1].startswith("🥈") and "A" in lines[1]
