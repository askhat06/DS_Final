"""FR-3 trip cancel: bookings, tickets, refunds and outbox in one transaction."""
import asyncio
from decimal import Decimal

from sqlalchemy import text

from app.core.db import SessionLocal
from tests.booking.integration.conftest import token
from tests.booking.integration.helpers import hold_body


def admin(w):
    return token(w.users[2], "ADMIN")


async def fetch(sql: str, **params):
    async with SessionLocal() as s:
        return (await s.execute(text(sql), params)).all()


async def test_cancel_trip_cancels_bookings_and_refunds_paid_ones(client, world):
    u1, u2 = world.users[0], world.users[1]
    paid = await world.insert_booking(u1, world.trip_id, world.seats[0], 0, 2, "CONFIRMED", 8000)
    held = await world.insert_booking(u2, world.trip_id, world.seats[1], 0, 1, "HELD", 5000,
                                      held_for_s=600)
    other_trip = await world.add_trip(hours_ahead=96)
    untouched = await world.insert_booking(u1, other_trip, world.seats[0], 0, 2)

    r = await client.post(f"/admin/trips/{world.trip_id}/cancel", headers=admin(world))
    assert r.status_code == 200
    assert r.json() == {"trip_id": world.trip_id, "status": "CANCELLED",
                        "cancelled_bookings": 2, "refunded_bookings": 1,
                        "refund_total": "8000.00"}

    assert dict(await fetch("SELECT id, status FROM bookings")) == {
        paid: "CANCELLED", held: "CANCELLED", untouched: "CONFIRMED"}
    assert {s for (s,) in await fetch(
        "SELECT status FROM tickets WHERE trip_id = :t", t=world.trip_id)} == {"CANCELLED"}

    refunds = await fetch("SELECT booking_id, amount, gateway_ref FROM payments "
                          "WHERE kind = 'REFUND'")
    assert refunds == [(paid, Decimal("8000.00"), f"refund-booking-{paid}")]

    events = await fetch("SELECT type, aggregate_id FROM outbox_events ORDER BY id")
    assert events == [("booking.cancelled", paid), ("booking.cancelled", held),
                      ("trip.cancelled", world.trip_id)]


async def test_cancel_is_not_repeatable_and_blocks_further_use(client, world):
    bid = await world.insert_booking(world.users[0], world.trip_id, world.seats[0], 0, 2)
    h = admin(world)
    assert (await client.post(f"/admin/trips/{world.trip_id}/cancel", headers=h)
            ).status_code == 200

    again = await client.post(f"/admin/trips/{world.trip_id}/cancel", headers=h)
    assert again.status_code == 409 and again.json()["detail"]["code"] == "trip_not_cancellable"

    # the passenger cannot cancel/refund a second time through FR-8
    r = await client.post(f"/bookings/{bid}/cancel", headers=token(world.users[0]))
    assert r.status_code == 409
    assert len(await fetch("SELECT 1 FROM payments WHERE kind = 'REFUND'")) == 1

    # and nobody can hold seats on the cancelled trip
    r = await client.post("/bookings", json=hold_body(world, [world.seats[5]]),
                          headers=token(world.users[1]))
    assert r.status_code in (404, 409)


async def test_cancel_unknown_trip(client, world):
    r = await client.post("/admin/trips/999999/cancel", headers=admin(world))
    assert r.status_code == 404


async def test_cancel_requires_admin(client, world):
    r = await client.post(f"/admin/trips/{world.trip_id}/cancel", headers=token(world.users[0]))
    assert r.status_code == 403


async def test_cancel_races_with_holds_without_leaving_live_tickets(client, world):
    """Holds take the trip FOR SHARE, cancel takes it FOR UPDATE: every hold either commits
    before the cancel (and is then cancelled by it) or sees a cancelled trip. No live
    ticket may survive on a cancelled trip."""
    holds = [client.post("/bookings", json=hold_body(world, [seat]),
                         headers=token(world.users[i % 2]))
             for i, seat in enumerate(world.seats)]
    cancel = client.post(f"/admin/trips/{world.trip_id}/cancel", headers=admin(world))
    results = await asyncio.gather(*holds[:5], cancel, *holds[5:])

    assert results[5].status_code == 200
    assert all(r.status_code in (201, 404, 409) for r in results if r is not results[5])
    live = await fetch("SELECT id FROM tickets WHERE trip_id = :t "
                       "AND status IN ('HELD', 'CONFIRMED')", t=world.trip_id)
    assert live == []
    assert results[5].json()["cancelled_bookings"] == sum(
        r.status_code == 201 for r in results if r is not results[5])
