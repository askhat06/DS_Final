"""Alembic environment. The DB URL comes from env DATABASE_URL."""
import asyncio
import os
from logging.config import fileConfig

from sqlalchemy.ext.asyncio import create_async_engine

from alembic import context

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql+asyncpg://bus:bus@localhost:5432/bus"
)  # same default as app.core.config

config = context.config
if config.config_file_name:
    fileConfig(config.config_file_name)

target_metadata = None  # migrations are explicit SQL, no autogenerate


def _run(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def _run_async() -> None:
    engine = create_async_engine(DATABASE_URL)
    async with engine.connect() as conn:
        await conn.run_sync(_run)
    await engine.dispose()


if context.is_offline_mode():
    context.configure(url=DATABASE_URL, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(_run_async())
