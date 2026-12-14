import db_seed
from conftest import FakeConn, FakePool, run


def test_run_seed_executes_backfills():
    conn = FakeConn()
    run(db_seed.run_seed(FakePool(conn)))
    joined = " ".join(q for _, q, _ in conn.queries)
    assert "feature_flags" in joined
    assert "user_settings" in joined
    assert "INSERT INTO activity" in joined
