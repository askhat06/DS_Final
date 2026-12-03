"""FR-10 / NFR-6: unpaid holds expire and the seats return to sale; replicas never collide."""
import asyncio

from sqlalchemy import text

from app.core.db import SessionLocal
from app.workers.expiry import expire_holds
from tests.booking.integration.conftest import token
from tests.booking.integration.helpers import hold_body
from tests.payments.integration.fixtures import rows, scalar


async def _lapsed(world, seat_idx: int, user: int = 0) -> int:
    return await world.insert_booking(world.users[user], world.trip_id, world.seats[seat_idx],
                                      0, 2, status="HELD", held_for_s=-1)


async def test_expires_only_lapsed_holds(client, world):
    lapsed = await _lapsed(world, 0)
    live = await world.insert_booking(world.users[0], world.trip_id, world.seats[1], 0, 2,
                                      status="HELD", held_for_s=600)
    paid = await world.insert_booking(world.users[1], world.trip_id, world.seats[2], 0, 2)

    assert await expire_holds() == 1

    assert dict(await rows("SELECT id, status FROM bookings")) == {
        lapsed: "EXPIRED", live: "HELD", paid: "CONFIRMED"}
    assert await rows("SELECT status FROM tickets WHERE booking_id = :b", b=lapsed) == [
        ("EXPIRED",)]
    events = await rows("SELECT type, aggregate_id, payload FROM outbox_events")
    assert [(t, a) for t, a, _ in events] == [("booking.expired", lapsed)]
    assert events[0][2] == {"booking_id": lapsed, "user_id": world.users[0]}
    assert await expire_holds() == 0  # nothing left, no duplicate events


async def test_expired_seat_is_back_on_sale(client, world):
    """NFR-6: after the worker pass another passenger can hold the very same seat."""
    await world.insert_booking(world.users[0], world.trip_id, world.seats[0], 0, 2,
                               status="HELD", held_for_s=0.2)
    await asyncio.sleep(0.4)
    assert await expire_holds() == 1

    seats = (await client.get(f"/trips/{world.trip_id}/seats",
                              params={"from": world.A, "to": world.C})).json()
    assert seats["seats"][0]["available"] is True
    r = await client.post("/bookings", json=hold_body(world, [world.seats[0]]),
                          headers=token(world.users[1]))
    assert r.status_code == 201


async def test_concurrent_workers_expire_each_booking_exactly_once(client, world):
    """Three replicas run the worker at the same moment: SKIP LOCKED splits the work."""
    trips = [world.trip_id] + [await world.add_trip(hours_ahead=72 + i) for i in range(2)]
    for trip in trips:
        for seat in world.seats:
            await world.insert_booking(world.users[0], trip, seat, 0, 2, status="HELD",
                                       held_for_s=-1)

    async def replica() -> int:
        total = 0
        while n := await expire_holds(batch_size=4):
            total += n
        return total

    done = await asyncio.gather(*[replica() for _ in range(3)])

    assert sum(done) == 30
    assert await scalar("SELECT count(*) FROM bookings WHERE status = 'EXPIRED'") == 30
    assert await scalar("SELECT count(*) FROM outbox_events WHERE type = 'booking.expired'") == 30
    assert await scalar("SELECT count(DISTINCT aggregate_id) FROM outbox_events") == 30


async def test_worker_skips_a_booking_locked_by_a_payment_without_waiting(client, world):
    locked = await _lapsed(world, 0)
    other = await _lapsed(world, 1)
    async with SessionLocal() as s, s.begin():  # e.g. a payment finalising this booking
        await s.execute(text("SELECT 1 FROM bookings WHERE id = :b FOR UPDATE"), {"b": locked})
        assert await asyncio.wait_for(expire_holds(), timeout=2) == 1  # did not block
    assert dict(await rows("SELECT id, status FROM bookings")) == {
        locked: "HELD", other: "EXPIRED"}
    assert await expire_holds() == 1  # picked up on the next pass
