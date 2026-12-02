import asyncio

from sqlalchemy import text

from app.core.db import SessionLocal
from tests.booking.integration.conftest import token
from tests.booking.integration.helpers import hold_body


async def _count(table):
    async with SessionLocal() as s:
        return (await s.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one()


async def test_retry_replays_same_response(client, world):
    h = {**token(world.users[0]), "Idempotency-Key": "k-1"}
    body = hold_body(world, [world.seats[0]])
    r1 = await client.post("/bookings", json=body, headers=h)
    r2 = await client.post("/bookings", json=body, headers=h)
    assert r1.status_code == r2.status_code == 201 and r1.json() == r2.json()
    assert await _count("bookings") == 1 and await _count("tickets") == 1


async def test_same_key_different_body_is_422(client, world):
    h = {**token(world.users[0]), "Idempotency-Key": "k-2"}
    await client.post("/bookings", json=hold_body(world, [world.seats[0]]), headers=h)
    r = await client.post("/bookings", json=hold_body(world, [world.seats[1]]), headers=h)
    assert r.status_code == 422


async def test_concurrent_duplicates_create_one_booking(client, world):
    h = {**token(world.users[0]), "Idempotency-Key": "k-3"}
    body = hold_body(world, [world.seats[0]])
    rs = await asyncio.gather(*[client.post("/bookings", json=body, headers=h)
                                for _ in range(10)])
    codes = sorted(r.status_code for r in rs)
    assert codes.count(201) >= 1 and set(codes) <= {201, 409}
    assert await _count("bookings") == 1


async def test_failed_request_is_not_cached(client, world):
    # seat taken by someone else -> 409 and key released; after it is freed, retry works
    await client.post("/bookings", json=hold_body(world, [world.seats[0]]),
                      headers=token(world.users[1]))
    h = {**token(world.users[0]), "Idempotency-Key": "k-4"}
    body = hold_body(world, [world.seats[0]])
    assert (await client.post("/bookings", json=body, headers=h)).status_code == 409
    assert await _count("idempotency_keys") == 0
    async with SessionLocal() as s, s.begin():
        await s.execute(text("UPDATE tickets SET status='CANCELLED'"))
        await s.execute(text("UPDATE bookings SET status='CANCELLED'"))
    assert (await client.post("/bookings", json=body, headers=h)).status_code == 201


async def test_stale_in_progress_key_is_taken_over(client, world):
    u = world.users[0]
    from app.core.idempotency import request_hash
    body = hold_body(world, [world.seats[0]])
    async with SessionLocal() as s, s.begin():
        await s.execute(text(
            "INSERT INTO idempotency_keys (user_id, key, request_hash, status, created_at) "
            "VALUES (:u, 'k-5', :h, 'IN_PROGRESS', now() - interval '5 minutes')"),
            {"u": u, "h": request_hash("POST", "/bookings", body)})
    h = {**token(u), "Idempotency-Key": "k-5"}
    assert (await client.post("/bookings", json=body, headers=h)).status_code == 201


async def test_fresh_in_progress_key_is_409(client, world):
    u = world.users[0]
    from app.core.idempotency import request_hash
    body = hold_body(world, [world.seats[0]])
    async with SessionLocal() as s, s.begin():
        await s.execute(text(
            "INSERT INTO idempotency_keys (user_id, key, request_hash, status) "
            "VALUES (:u, 'k-6', :h, 'IN_PROGRESS')"),
            {"u": u, "h": request_hash("POST", "/bookings", body)})
    h = {**token(u), "Idempotency-Key": "k-6"}
    assert (await client.post("/bookings", json=body, headers=h)).status_code == 409


async def test_cancel_is_idempotent(client, world):
    bid = await world.insert_booking(world.users[0], world.trip_id, world.seats[0], 0, 2)
    h = {**token(world.users[0]), "Idempotency-Key": "k-7"}
    r1 = await client.post(f"/bookings/{bid}/cancel", headers=h)
    r2 = await client.post(f"/bookings/{bid}/cancel", headers=h)
    assert r1.status_code == r2.status_code == 200 and r1.json() == r2.json()
    assert await _count("payments") == 1
