from sqlalchemy import text

from app.core.db import SessionLocal
from tests.booking.integration.conftest import token
from tests.booking.integration.helpers import hold_body


async def test_hold_success(client, world):
    u = world.users[0]
    r = await client.post("/bookings", json=hold_body(world, world.seats[:2]),
                          headers=token(u))
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["status"] == "HELD" and b["total_amount"] == "16000.00"
    assert len(b["tickets"]) == 2 and b["tickets"][0]["price"] == "8000.00"
    assert b["tickets"][0]["seat_number"] == 1 and b["hold_expires_at"]
    async with SessionLocal() as s:
        mins = (await s.execute(text(
            "SELECT extract(epoch FROM hold_expires_at - created_at)/60 FROM bookings"
        ))).scalar_one()
    assert round(float(mins)) == 10


async def test_second_buyer_same_segment_conflicts(client, world):
    body = hold_body(world, [world.seats[0]])
    assert (await client.post("/bookings", json=body, headers=token(world.users[0]))
            ).status_code == 201
    r = await client.post("/bookings", json=body, headers=token(world.users[1]))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "seat_unavailable"


async def test_disjoint_segments_both_succeed(client, world):
    s = [world.seats[0]]
    r1 = await client.post("/bookings", json=hold_body(world, s, "A", "B"),
                           headers=token(world.users[0]))
    r2 = await client.post("/bookings", json=hold_body(world, s, "B", "C"),
                           headers=token(world.users[1]))
    assert r1.status_code == 201 and r2.status_code == 201
    r3 = await client.post("/bookings", json=hold_body(world, s, "A", "C"),
                           headers=token(world.users[1]))
    assert r3.status_code == 409


async def test_partial_conflict_is_all_or_nothing(client, world):
    await client.post("/bookings", json=hold_body(world, [world.seats[1]]),
                      headers=token(world.users[0]))
    r = await client.post("/bookings", json=hold_body(world, world.seats[:3]),
                          headers=token(world.users[1]))
    assert r.status_code == 409 and r.json()["detail"]["seat_ids"] == [world.seats[1]]
    async with SessionLocal() as s:
        n = (await s.execute(text("SELECT count(*) FROM bookings"))).scalar_one()
    assert n == 1


async def test_expired_hold_is_reclaimed_inline(client, world):
    await world.insert_booking(world.users[0], world.trip_id, world.seats[0], 0, 2,
                               status="HELD", held_for_s=-30)
    r = await client.post("/bookings", json=hold_body(world, [world.seats[0]]),
                          headers=token(world.users[1]))
    assert r.status_code == 201
    async with SessionLocal() as s:
        st = (await s.execute(text(
            "SELECT status FROM bookings WHERE user_id = :u"), {"u": world.users[0]})
        ).scalar_one()
    assert st == "EXPIRED"


async def test_validation_and_auth(client, world):
    h = token(world.users[0])
    assert (await client.post("/bookings", json=hold_body(world, []), headers=h)
            ).status_code == 400
    dup = hold_body(world, [world.seats[0], world.seats[0]])
    assert (await client.post("/bookings", json=dup, headers=h)).status_code == 400
    too_many = hold_body(world, world.seats[:7])
    assert (await client.post("/bookings", json=too_many, headers=h)).status_code == 400
    same = hold_body(world, [world.seats[0]], "A", "A")
    assert (await client.post("/bookings", json=same, headers=h)).status_code == 400
    ok = hold_body(world, [world.seats[0]])
    assert (await client.post("/bookings", json=ok)).status_code == 401
    assert (await client.post("/bookings", json=ok, headers=token(world.users[2], "ADMIN"))
            ).status_code == 403
    bad = {"Authorization": "Bearer nonsense"}
    assert (await client.post("/bookings", json=ok, headers=bad)).status_code == 401
    assert (await client.post("/bookings", json=hold_body(world, [999999]), headers=h)
            ).status_code == 400
    assert (await client.post("/bookings", json=hold_body(world, [world.seats[0]], "C", "A"),
                              headers=h)).status_code == 400
    assert (await client.post("/bookings", json=hold_body(world, [world.seats[0]],
                                                          trip_id=999999), headers=h)
            ).status_code == 404


async def test_cannot_hold_cancelled_or_departed_trip(client, world):
    h = token(world.users[0])
    for kw in (dict(status="CANCELLED"), dict(hours_ahead=-2)):
        trip = await world.add_trip(**kw)
        r = await client.post("/bookings", json=hold_body(world, [world.seats[0]],
                                                          trip_id=trip), headers=h)
        assert r.status_code == 409


async def test_seat_from_other_bus_rejected(client, world):
    async with SessionLocal() as s, s.begin():
        bus = (await s.execute(text(
            "INSERT INTO buses (plate_number, seat_count) VALUES ('B2', 1) RETURNING id"
        ))).scalar_one()
        other = (await s.execute(text(
            "INSERT INTO seats (bus_id, seat_number) VALUES (:b, 1) RETURNING id"),
            {"b": bus})).scalar_one()
    r = await client.post("/bookings", json=hold_body(world, [other]),
                          headers=token(world.users[0]))
    assert r.status_code == 400 and r.json()["detail"]["code"] == "invalid_seats"
