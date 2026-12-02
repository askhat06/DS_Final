from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[3]
_container = None


def _resolve_url() -> str:
    """TEST_DATABASE_URL if set (CI service / local), else a throw-away testcontainer."""
    global _container
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        return url
    from testcontainers.postgres import PostgresContainer  # needs Docker

    _container = PostgresContainer("postgres:16", driver="asyncpg")
    _container.start()
    return _container.get_connection_url()


os.environ["DATABASE_URL"] = _resolve_url()  # before the app creates its engine

from app.core.config import get_settings  # noqa: E402

get_settings.cache_clear()

from app.core.db import engine  # noqa: E402
from app.core.security import create_access_token  # noqa: E402
from app.main import app  # noqa: E402


def pytest_sessionfinish(session, exitstatus):
    if _container:
        _container.stop()


@pytest.fixture(scope="session", autouse=True)
def migrated():
    env = {**os.environ, "DATABASE_URL": os.environ["DATABASE_URL"]}
    for cmd in (["downgrade", "base"], ["upgrade", "head"]):
        subprocess.run([sys.executable, "-m", "alembic", *cmd], cwd=ROOT, env=env, check=True)


@pytest_asyncio.fixture(autouse=True)
async def clean_db(migrated):
    async with engine.begin() as c:
        await c.execute(text(
            "TRUNCATE outbox_events, idempotency_keys, payments, tickets, bookings, trips, "
            "seats, buses, route_stops, routes, stations, users RESTART IDENTITY CASCADE"))


@pytest_asyncio.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def token(user_id: int, role: str = "USER") -> dict:
    return {"Authorization": f"Bearer {create_access_token(user_id, role)}"}


from tests.booking.integration.helpers import world  # noqa: E402,F401
