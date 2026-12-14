"""add vocabulary created_at

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-14
"""
import sqlalchemy as sa

from alembic import op

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None

def upgrade() -> None:
    op.add_column('vocabulary', sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))

def downgrade() -> None:
    op.drop_column('vocabulary', 'created_at')
