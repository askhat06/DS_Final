"""NFR-1: no double selling, enforced by the row lock AND by the DB constraint."""
import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.db import SessionLocal
from app.core.errors import pg_sqlstate
from app.main import app
from tests.booking.integration.conftest import token
from tests.booking.integration.helpers import hold_body

OVERLAP_SQL = """
SELECT count(*) FROM tickets a JOIN tickets b
  ON a.id < b.id AND a.trip_id = b.trip_id AND a.seat_id = b.seat_id
 AND a.from_idx < b.to_idx AND a.to_idx > b.from_idx
WHERE a.status IN ('HELD','CONFIRMED') AND b.status IN ('HELD','CONFIRMED')"""


async def _insert_ticket(world, bid, frm, to):
    async with SessionLocal() as s, s.begin():
        await s.execute(text(
            "INSERT INTO tickets (booking_id, trip_id, seat_id, from_idx, to_idx, "
            "passenger_name, price, status) VALUES (:b, :t, :s, :f, :to, 'X', 1, 'HELD')"),
            {"b": bid, "t": world.trip_id, "s": world.seats[0], "f": frm, "to": to})


async def test_db_constraint_rejects_overlap_even_without_lock(world):
    b1 = await world.insert_booking(world.users[0], world.trip_id, world.seats[1], 0, 1)
    await _insert_ticket(world, b1, 0, 2)
    with pytest.raises(IntegrityError) as e:
        await _insert_ticket(world, b1, 1, 3)  # (1,3) overlaps (0,2)
    assert pg_sqlstate(e.value) == "23P01"
    await _insert_ticket(world, b1, 2, 3)  # adjacent segment is fine


async def test_cancelled_tickets_do_not_block(world):
    b1 = await world.insert_booking(world.users[0], world.trip_id, world.seats[1], 0, 1)
    await _insert_ticket(world, b1, 0, 2)
    async with SessionLocal() as s, s.begin():
        await s.execute(text("UPDATE tickets SET status='CANCELLED' WHERE seat_id=:s"),
                        {"s": world.seats[0]})
    await _insert_ticket(world, b1, 0, 2)


async def test_exclusion_violation_maps_to_409(client, world):
    """If the lock path were buggy the DB constraint fires and the API still says 409."""
    b1 = await world.insert_booking(world.users[0], world.trip_id, world.seats[1], 0, 1)
    await _insert_ticket(world, b1, 0, 2)

    @app.get("/_test/violate")
    async def violate():
        await _insert_ticket(world, b1, 0, 2)

    r = await client.get("/_test/violate")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "seat_unavailable"


async def test_100_concurrent_holds_one_seat_one_winner(client, world):
    users = [world.users[0], world.users[1]]
    body = hold_body(world, [world.seats[0]])
    rs = await asyncio.gather(*[
        client.post("/bookings", json=body, headers=token(users[i % 2])) for i in range(100)])
    codes = [r.status_code for r in rs]
    assert codes.count(201) == 1, codes
    assert codes.count(409) == 99, codes
    async with SessionLocal() as s:
        assert (await s.execute(text("SELECT count(*) FROM tickets WHERE status='HELD'"))
                ).scalar_one() == 1
        assert (await s.execute(text(OVERLAP_SQL))).scalar_one() == 0


async def test_concurrent_mixed_segments_never_overlap(client, world):
    """A-B, B-C and A-C race for the same seat: A-C excludes both others and vice versa."""
    segs = [("A", "B"), ("B", "C"), ("A", "C")]
    reqs = [client.post("/bookings", json=hold_body(world, [world.seats[0]], *segs[i % 3]),
                        headers=token(world.users[i % 2])) for i in range(90)]
    rs = await asyncio.gather(*reqs)
    assert all(r.status_code in (201, 409) for r in rs)
    assert sum(r.status_code == 201 for r in rs) in (1, 2)  # {A-C} or {A-B and B-C}
    async with SessionLocal() as s:
        assert (await s.execute(text(OVERLAP_SQL))).scalar_one() == 0


async def test_multi_seat_requests_in_opposite_order_do_not_deadlock(client, world):
    a, b = world.seats[0], world.seats[1]
    reqs = []
    for i in range(40):
        order = [a, b] if i % 2 else [b, a]
        reqs.append(client.post("/bookings", json=hold_body(world, order),
                                headers=token(world.users[i % 2])))
    rs = await asyncio.wait_for(asyncio.gather(*reqs), timeout=30)
    assert sum(r.status_code == 201 for r in rs) == 1
    assert all(r.status_code in (201, 409) for r in rs)


async def test_hold_then_expire_then_rebook_under_race(client, world):
    await world.insert_booking(world.users[0], world.trip_id, world.seats[0], 0, 2,
                               status="HELD", held_for_s=-10)
    body = hold_body(world, [world.seats[0]])
    rs = await asyncio.gather(*[client.post("/bookings", json=body,
                                            headers=token(world.users[1])) for _ in range(20)])
    assert sum(r.status_code == 201 for r in rs) == 1
