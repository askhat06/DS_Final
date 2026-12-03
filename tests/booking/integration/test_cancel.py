import pytest
from sqlalchemy import text

from app.core.db import SessionLocal
from tests.booking.integration.conftest import token


async def _cancel(client, w, bid, user=None):
    return await client.post(f"/bookings/{bid}/cancel",
                             headers=token(user or w.users[0]))


@pytest.mark.parametrize("hours,pct,amount", [(48, 100, "8000.00"), (10, 50, "4000.00"),
                                              (1, 0, "0.00")])
async def test_refund_bands(client, world, hours, pct, amount):
    trip = await world.add_trip(hours_ahead=hours)
    bid = await world.insert_booking(world.users[0], trip, world.seats[0], 0, 2)
    r = await _cancel(client, world, bid)
    assert r.status_code == 200, r.text
    assert r.json() == {"booking_id": bid, "status": "CANCELLED",
                        "refund_percent": pct, "refund_amount": amount}
    async with SessionLocal() as s:
        refunds = (await s.execute(text(
            "SELECT amount FROM payments WHERE kind='REFUND'"))).all()
        tickets = (await s.execute(text("SELECT status FROM tickets"))).scalars().all()
        events = (await s.execute(text(
            "SELECT type FROM outbox_events WHERE sent_at IS NULL"))).scalars().all()
    assert len(refunds) == (1 if pct else 0)
    assert tickets == ["CANCELLED"] and events == ["booking.cancelled"]


async def test_cancel_after_departure_rejected(client, world):
    trip = await world.add_trip(hours_ahead=-1)
    bid = await world.insert_booking(world.users[0], trip, world.seats[0], 0, 2)
    r = await _cancel(client, world, bid)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "trip_departed"


async def test_cancel_frees_seat(client, world):
    bid = await world.insert_booking(world.users[0], world.trip_id, world.seats[0], 0, 2)
    await _cancel(client, world, bid)
    body = (await client.get(f"/trips/{world.trip_id}/seats",
                             params={"from": world.A, "to": world.C})).json()
    assert body["free_count"] == 10


async def test_cancel_held_booking_has_no_refund(client, world):
    bid = await world.insert_booking(world.users[0], world.trip_id, world.seats[0], 0, 2,
                                     status="HELD", held_for_s=600)
    r = await _cancel(client, world, bid)
    assert r.json()["refund_amount"] == "0.00" and r.json()["refund_percent"] == 0
    async with SessionLocal() as s:
        assert (await s.execute(text("SELECT count(*) FROM payments"))).scalar_one() == 0


async def test_cancel_twice_conflicts(client, world):
    bid = await world.insert_booking(world.users[0], world.trip_id, world.seats[0], 0, 2)
    assert (await _cancel(client, world, bid)).status_code == 200
    assert (await _cancel(client, world, bid)).status_code == 409


async def test_cancel_foreign_or_missing_is_404(client, world):
    bid = await world.insert_booking(world.users[0], world.trip_id, world.seats[0], 0, 2)
    assert (await _cancel(client, world, bid, user=world.users[1])).status_code == 404
    assert (await _cancel(client, world, 99999)).status_code == 404
    assert (await client.post(f"/bookings/{bid}/cancel")).status_code == 401


async def test_cancel_on_cancelled_trip_rejected(client, world):
    trip = await world.add_trip(status="CANCELLED")
    bid = await world.insert_booking(world.users[0], trip, world.seats[0], 0, 2)
    r = await _cancel(client, world, bid)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "trip_cancelled"
