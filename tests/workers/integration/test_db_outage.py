"""PC behaviour: when PostgreSQL is unreachable the API answers 503, never 500 or a guess."""
import asyncio

import pytest
from sqlalchemy.exc import OperationalError

from app.core.db import get_session
from app.main import app
from app.workers import runner
from tests.booking.integration.conftest import token


@pytest.mark.parametrize("error", [
    ConnectionRefusedError(111, "Connection refused"),
    OSError("Name or service not known"),
    OperationalError("SELECT 1", {}, Exception("server closed the connection")),
])
async def test_unreachable_database_is_503(client, world, error):
    async def broken_session():
        raise error
        yield  # pragma: no cover

    app.dependency_overrides[get_session] = broken_session
    try:
        r = await client.get("/me/bookings", headers=token(world.users[0]))
    finally:
        app.dependency_overrides.pop(get_session)
    assert r.status_code == 503 and r.headers["Retry-After"] == "2"
    assert r.json()["detail"]["code"] == "database_unavailable"


async def test_worker_survives_a_database_outage(caplog):
    calls = 0
    third_call = asyncio.Event()

    async def job() -> int:
        nonlocal calls
        calls += 1
        if calls == 3:
            third_call.set()
        raise ConnectionRefusedError(111, "Connection refused")

    stop = asyncio.Event()
    task = asyncio.create_task(runner._loop(runner.Job("db-down", 0.01, job), stop))
    await asyncio.wait_for(third_call.wait(), timeout=2)
    stop.set()
    await asyncio.wait_for(task, timeout=1)
    assert "database unavailable (ConnectionRefusedError)" in caplog.text
