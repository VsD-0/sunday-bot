"""Идемпотентный seed: feature_flags, начальные записи. Вызывается из main.py после миграций."""
import logging

import asyncpg


async def run_seed(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO feature_flags (key, description, enabled, rollout)
               VALUES ('experiment_hello', 'Демо A/B: текст приветствия', TRUE, 50)
               ON CONFLICT (key) DO NOTHING"""
        )
        # user_settings для существующих пользователей vocabulary
        await conn.execute(
            """INSERT INTO user_settings (user_id)
               SELECT DISTINCT user_id FROM vocabulary
               ON CONFLICT (user_id) DO NOTHING"""
        )
        # Одноразовый бэкфилл активности из истории за последний год
        await conn.execute(
            """INSERT INTO activity (user_id, day, actions)
               SELECT user_id, ("timestamp" AT TIME ZONE 'UTC')::date, COUNT(*)
               FROM history
               WHERE role = 'user' AND "timestamp" >= now() - interval '365 days'
               GROUP BY 1, 2
               ON CONFLICT (user_id, day) DO NOTHING"""
        )
        # Чистим возможный артефакт прошлых попыток миграции
        await conn.execute("ALTER TABLE history DROP COLUMN IF EXISTS created_at")
        logging.info("seed: feature_flags, user_settings backfill, activity backfill — done")
