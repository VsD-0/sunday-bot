"""Alembic env: поддерживает Supabase pooler (transaction mode, без prepared statements)."""
import os
import re
from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool

from alembic import context
from db_models import Base  # noqa: I001

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _build_url() -> str:
    """URL для миграций: прямой порт 5432 предпочтительнее pooler:6543."""
    url = (
        os.getenv("MIGRATION_DATABASE_URL")
        or os.getenv("DATABASE_URL")
        or ""
    ).strip()
    if not url:
        raise RuntimeError("DATABASE_URL or MIGRATION_DATABASE_URL is required")
    # убираем ?sslmode=... и прочие query-params — alembic сам добавит что нужно
    url = re.sub(r"\?.*$", "", url)
    # pooler:6543 → direct:5432, если host содержит .pooler.
    if ".pooler." in url:
        url = re.sub(r":6543/", ":5432/", url)
        # pooler host aws-0-xxx.pooler.supabase.com → db.xxx.supabase.co (прямой)
        url = re.sub(
            r"@aws-\d+-[a-z0-9-]+\.pooler\.supabase\.com",
            lambda m: "@" + _direct_host_from_pooler(m.group(0)),
            url,
        )
    if "?" in url:
        sep = "&"
    else:
        sep = "?"
    return url + sep + "sslmode=require"


def _direct_host_from_pooler(pooler_at: str) -> str:
    """Из pooler-хоста нельзя восстановить прямой — используем env DIRECT_DB_HOST если задан."""
    direct = os.getenv("DIRECT_DB_HOST")
    if direct:
        return direct
    # fallback: оставляем pooler, alembic подключится через него (prepared statements отключены ниже)
    return pooler_at.lstrip("@")


def run_migrations_offline() -> None:
    context.configure(
        url=_build_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    url = _build_url()
    configuration = config.get_section(config.config_ini_file, {})
    configuration["sqlalchemy.url"] = url
    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args={
            "options": "-c statement_timeout=60000",
        },
    )
    with connectable.connect() as connection:
        # Supabase pooler не любит prepared statements — отключаем
        connection = connection.execution_options(prepared_statement_cache_size=0)
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            transaction_per_migration=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
