"""uq_payments_one_live_charge: at most one PENDING-or-SUCCEEDED charge per booking.

The booking row lock normally keeps the index from ever firing, so these tests create the
situations a lock cannot cover: a write that bypassed the payment path, and a live charge
that was not visible when the code looked for it.
"""
import pytest
from sqlalchemy.exc import IntegrityError

from app.payments import service
from tests.payments.integration.fixtures import execute, hold, pay, rows, scalar

INSERT_CHARGE = """INSERT INTO payments (booking_id, kind, amount, status, gateway_ref)
                   VALUES (:b, 'CHARGE', 8000, :st, :ref)"""


async def test_database_refuses_a_second_live_charge(client, world, gateway):
    booking = await hold(client, world)
    b = booking["id"]
    await execute(INSERT_CHARGE, b=b, st="FAILED", ref="f1")
    await execute(INSERT_CHARGE, b=b, st="FAILED", ref="f2")  # failed attempts: unlimited
    await execute(INSERT_CHARGE, b=b, st="SUCCEEDED", ref="s1")

    for status in ("PENDING", "SUCCEEDED"):
        with pytest.raises(IntegrityError) as err:
            await execute(INSERT_CHARGE, b=b, st=status, ref=f"x-{status}")
        assert service._violated_constraint(err.value) == service.LIVE_CHARGE_INDEX


async def test_held_booking_with_a_succeeded_charge_is_not_charged_again(client, world,
                                                                         gateway):
    """Inconsistent state written around the API: booking HELD, charge SUCCEEDED."""
    booking = await hold(client, world)
    await execute(INSERT_CHARGE, b=booking["id"], st="SUCCEEDED", ref="chg_manual")

    r = await pay(client, world, booking["id"])

    assert r.status_code == 409 and r.json()["detail"]["code"] == "booking_already_paid"
    assert gateway.state.charge_calls == 0
    assert await scalar("SELECT count(*) FROM payments") == 1


async def _hide_live_charge_once(monkeypatch):
    """The first lookup misses the existing live charge (as if it was not visible yet),
    so the code goes on to INSERT and the unique index has to stop it."""
    real = service._live_charge
    calls = 0

    async def flaky(s, booking_id):
        nonlocal calls
        calls += 1
        return None if calls == 1 else await real(s, booking_id)

    monkeypatch.setattr(service, "_live_charge", flaky)


async def test_index_violation_reuses_the_pending_charge(client, world, gateway, monkeypatch):
    booking = await hold(client, world)
    await execute(INSERT_CHARGE, b=booking["id"], st="PENDING", ref="chg_existing")
    await _hide_live_charge_once(monkeypatch)

    r = await pay(client, world, booking["id"])

    assert r.status_code == 200 and r.json()["gateway_ref"] == "chg_existing"
    assert await rows("SELECT status, gateway_ref FROM payments") == [
        ("SUCCEEDED", "chg_existing")]
    assert len(gateway.state.charges) == 1


async def test_index_violation_on_a_paid_booking_is_409_not_500(client, world, gateway,
                                                                monkeypatch):
    booking = await hold(client, world)
    await execute(INSERT_CHARGE, b=booking["id"], st="SUCCEEDED", ref="chg_paid")
    await _hide_live_charge_once(monkeypatch)

    r = await pay(client, world, booking["id"], key="k")

    assert r.status_code == 409 and r.json()["detail"]["code"] == "booking_already_paid"
    assert gateway.state.charge_calls == 0
    assert await scalar("SELECT count(*) FROM payments") == 1
    assert await scalar("SELECT count(*) FROM idempotency_keys") == 0  # retry allowed
