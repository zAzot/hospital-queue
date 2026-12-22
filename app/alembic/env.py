import asyncio
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import create_async_engine

from hospital.models import Base

config = context.config
if config.config_file_name:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _url() -> str:
    # Міграції ходять у Postgres напряму, повз PgBouncer, від імені власника схеми.
    if os.environ.get("MIGRATION_DATABASE_URL"):
        return os.environ["MIGRATION_DATABASE_URL"]
    password_file = os.environ.get("MIGRATION_DB_PASSWORD_FILE")
    password = open(password_file, encoding="utf-8").read().strip() if password_file else None
    return URL.create(
        "postgresql+asyncpg",
        username=os.environ["MIGRATION_DB_USER"],
        password=password,
        host=os.environ.get("MIGRATION_DB_HOST", "postgres"),
        port=int(os.environ.get("MIGRATION_DB_PORT", "5432")),
        database=os.environ["MIGRATION_DB_NAME"],
    ).render_as_string(hide_password=False)


def _run(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_online() -> None:
    engine = create_async_engine(_url())
    async with engine.connect() as connection:
        await connection.run_sync(_run)
    await engine.dispose()


if context.is_offline_mode():
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(run_online())
