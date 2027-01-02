"""Alembic env: поддерживает Supabase pooler (transaction mode, без prepared statements)."""
import re
from logging.config import fileConfig

from dotenv import load_dotenv
from sqlalchemy import engine_from_config, pool  # noqa: E402

from alembic import context  # noqa: E402
from config import settings
from db_models import Base  # noqa: E402, I001

load_dotenv()

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _build_url() -> str:
    """URL для миграций: прямой порт 5432 предпочтительнее pooler:6543."""
    url = settings.migration_database_url or settings.database_url
    if not url:
        raise RuntimeError("DATABASE_URL or MIGRATION_DATABASE_URL is required")
    # убираем ?sslmode=... и прочие query-params — alembic сам добавит что нужно
    url = re.sub(r"\?.*$", "", url)
    # SQLAlchemy 2.1 для postgresql:// по умолчанию выбирает psycopg3,
    # которого нет в requirements.txt — фиксируем установленный psycopg2
    url = re.sub(r"^postgres(?:ql)?://", "postgresql+psycopg2://", url)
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
    sslmode = settings.db_sslmode
    return _assert_ascii_url(url + sep + f"sslmode={sslmode}")

def _assert_ascii_url(url: str) -> str:
    bad = [(i, ch) for i, ch in enumerate(url) if ord(ch) > 127]
    if bad:
        preview = ", ".join(f"позиция {i}: U+{ord(ch):04X}" for i, ch in bad[:5])
        raise RuntimeError(
            f"Строка подключения содержит не-ASCII символы ({preview}). "
            "Обычно это кракозябры после вставки пароля в .env через консоль cp1251: "
            "открой .env в редакторе, удали странные символы или задай новый ASCII-пароль в Supabase."
        )
    return url

def _direct_host_from_pooler(pooler_at: str) -> str:
    """Из pooler-хоста нельзя восстановить прямой — используем env DIRECT_DB_HOST если задан."""
    direct = settings.direct_db_host or None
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
    """Run migrations in 'online' mode."""
    url = _build_url()

    # Получаем конфигурацию из alembic.ini
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = url

    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args={
            "options": "-c statement_timeout=60000",
        },
    )

    try:
        with connectable.connect() as connection:
            connection = connection.execution_options(prepared_statement_cache_size=0)
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                compare_type=True,
                transaction_per_migration=True,
            )
            with context.begin_transaction():
                context.run_migrations()
    except UnicodeDecodeError as e:
        raise RuntimeError(
            "psycopg2 не смог декодировать сообщение об ошибке подключения "
            "(локализованный текст Windows в cp1251). Почти всегда это значит, что хост "
            "недоступен из текущей сети: direct-хост db.*.supabase.co часто IPv6-only. "
            "Локально оставь MIGRATION_DATABASE_URL и DIRECT_DB_HOST пустыми — "
            "тогда берётся pooler из DATABASE_URL (IPv4, session-режим)."
        ) from e


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
