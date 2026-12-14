"""add vocabulary created_at (idempotent)

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-14
"""
import sqlalchemy as sa

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def _has_column(table: str, column: str) -> bool:
    insp = sa.inspect(op.get_bind())
    return any(c["name"] == column for c in insp.get_columns(table))


def upgrade() -> None:
    if not _has_column("vocabulary", "created_at"):
        op.add_column(
            "vocabulary",
            sa.Column("created_at", sa.DateTime(timezone=True),
                      server_default=sa.func.now(), nullable=False),
        )


def downgrade() -> None:
    if _has_column("vocabulary", "created_at"):
        op.drop_column("vocabulary", "created_at")
