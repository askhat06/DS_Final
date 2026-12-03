"""Shared fixtures for part C integration tests: the in-process payment gateway mock.

The real `payment_mock` FastAPI app is mounted through httpx.ASGITransport, so tests drive
the exact gateway code that runs in the `payment-mock` container, including its fault
injection, without a network hop. Short timeouts keep fault tests fast.
"""
from __future__ import annotations

from dataclasses import dataclass

import httpx
import pytest_asyncio
from sqlalchemy import text

from app.core.db import SessionLocal
from app.payments.gateway import PaymentGateway, set_gateway
from payment_mock.main import Faults, State
from payment_mock.main import app as mock_app
from payment_mock.main import state as mock_state
from tests.booking.integration.conftest import token
from tests.booking.integration.helpers import hold_body

GATEWAY_TIMEOUT = 0.3


@dataclass
class MockGateway:
    state: State
    client: PaymentGateway

    def faults(self, **kwargs) -> None:
        self.state.faults = Faults(**kwargs)

    @property
    def approved(self) -> list:
        return [c for c in self.state.charges.values() if c.status == "APPROVED"]


@pytest_asyncio.fixture
async def gateway():
    mock_state.reset()
    mock_state.faults = Faults()  # ignore MOCK_* env vars in tests
    client = PaymentGateway("http://payment-mock", timeout=GATEWAY_TIMEOUT, max_attempts=3,
                            backoff=0.01, transport=httpx.ASGITransport(app=mock_app))
    set_gateway(client)
    yield MockGateway(mock_state, client)
    set_gateway(None)
    await client.aclose()


async def hold(client, world, seats=None, user=0, frm="A", to="C") -> dict:
    """Create a HELD booking through the real FR-6 endpoint and return its JSON."""
    r = await client.post("/bookings", json=hold_body(world, seats or [world.seats[0]], frm, to),
                          headers=token(world.users[user]))
    assert r.status_code == 201, r.text
    return r.json()


async def pay(client, world, booking_id, key="pay-key-1", user=0, method=None):
    body = {"payment_method": method} if method else None
    return await client.post(f"/bookings/{booking_id}/payment", json=body,
                             headers={**token(world.users[user]), "Idempotency-Key": key})


async def rows(sql: str, **params) -> list:
    async with SessionLocal() as s:
        return list((await s.execute(text(sql), params)).all())


async def scalar(sql: str, **params):
    async with SessionLocal() as s:
        return (await s.execute(text(sql), params)).scalar_one()


async def execute(sql: str, **params) -> None:
    async with SessionLocal() as s, s.begin():
        await s.execute(text(sql), params)
