"""bootstrap schema: создать все таблицы из моделей SQLAlchemy

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-14
"""
from alembic import op
from db_models import Base

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # create_all с checkfirst=True (дефолт) пропустит существующие таблицы
    Base.metadata.create_all(bind=op.get_bind())


def downgrade() -> None:
    Base.metadata.drop_all(bind=op.get_bind())
