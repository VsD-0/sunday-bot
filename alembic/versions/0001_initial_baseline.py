"""initial baseline — отражает текущую схему Supabase

Revision ID: 0001
Revises:
Create Date: 2026-12-13
"""
from collections.abc import Sequence

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Таблицы создаются через Base.metadata.create_all в init_db при первом запуске.
    # Здесь — только пометка, что текущая схема = ревизия 0001.
    # Реальные CREATE TABLE выполнит alembic через metadata при отсутствии таблиц.
    pass


def downgrade() -> None:
    pass
