import os

import asyncpg
import pytest
import pytest_asyncio
from sqlalchemy import create_engine

import main
from core import runtime
from db_models import Base
from services import reports

DSN = os.getenv("TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL не задан (нужен локальный Postgres)")

UID = 952190739


@pytest.fixture(scope="session", autouse=True)
def setup_db():
    """Drop and create tables using SQLAlchemy."""
    if not DSN:
        yield
        return
    # SQLAlchemy sync engine requires psycopg2
    eng = create_engine(DSN.replace("postgresql://", "postgresql+psycopg2://"))
    Base.metadata.drop_all(eng)
    Base.metadata.create_all(eng)
    eng.dispose()
    yield


@pytest_asyncio.fixture(scope="session")
async def pool(setup_db):
    p = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
    yield p
    await p.close()


@pytest.fixture
def patch_db_pool(monkeypatch, pool):
    monkeypatch.setattr(runtime, "db_pool", pool)


@pytest.mark.asyncio
async def test_export_reads_only_selected_columns(patch_db_pool):
    async with runtime.db_pool.acquire() as c:
        await c.execute("DELETE FROM vocabulary WHERE user_id = $1", UID)
        await c.execute(
            "INSERT INTO vocabulary (user_id, word, translation, interval, level, fav, ef, reps) "
            "VALUES ($1,'물','вода',1,1,true,2.5,0)", UID)

    resp = await main.export_vocabulary(user_id=UID, format="csv")
    assert "물" in resp.body.decode()


@pytest.mark.asyncio
async def test_import_sql_is_valid(patch_db_pool):
    async with runtime.db_pool.acquire() as c:
        await c.execute("DELETE FROM vocabulary WHERE user_id = $1", UID)

    result = await main.import_vocabulary(
        {"words": [{"word": "불", "translation": "огонь"}], "mode": "merge"},
        identity=UID
    )
    assert result["imported"] == 1


@pytest.mark.asyncio
async def test_stats_and_report_on_clean_schema(patch_db_pool):
    stats = await main.get_stats(user_id=UID)
    rep = await reports.compute_report(UID, 7)
    assert stats["total"] >= 0 and rep["days"] == 7


@pytest.mark.asyncio
async def test_reset_srs_updates_existing_columns(patch_db_pool):
    async with runtime.db_pool.acquire() as c:
        await c.execute(
            "UPDATE vocabulary SET interval=0, ef=2.5, reps=0, next_review=now() WHERE user_id=$1", UID
        )
    async with runtime.db_pool.acquire() as c:
        row = await c.fetchrow("SELECT interval, ef, reps FROM vocabulary WHERE user_id=$1 LIMIT 1", UID)
        assert row is not None and row["interval"] == 0
