"""Transactional outbox relay: at-least-once delivery, idempotent consumer, no lost events."""
import asyncio
import json

from sqlalchemy import text

from app.core.db import SessionLocal
from app.notifications.relay import backoff_seconds, relay_once
from tests.booking.integration.conftest import token
from tests.payments.integration.fixtures import execute, hold, pay, rows, scalar


async def _event(event_type: str, payload: dict, aggregate_id: int = 1) -> int:
    async with SessionLocal() as s, s.begin():
        return (await s.execute(text(
            "INSERT INTO outbox_events (aggregate_id, type, payload) "
            "VALUES (:a, :t, CAST(:p AS jsonb)) RETURNING id"),
            {"a": aggregate_id, "t": event_type, "p": json.dumps(payload)})).scalar_one()


async def test_events_become_notifications_and_are_acknowledged(client, world):
    u = world.users[0]
    await _event("booking.confirmed", {"booking_id": 1, "user_id": u, "amount": "8000.00"})
    await _event("booking.expired", {"booking_id": 2, "user_id": u})

    assert await relay_once() == 2

    assert await scalar("SELECT count(*) FROM outbox_events WHERE sent_at IS NULL") == 0
    assert [s for (s,) in await rows("SELECT subject FROM notifications ORDER BY event_id")] == [
        "Booking #1 confirmed", "Hold expired: booking #2"]
    assert await relay_once() == 0


async def test_redelivery_after_a_crash_yields_one_notification(client, world):
    """At-least-once: the relay delivered but died before committing sent_at (simulated by
    clearing it). The event is delivered again; the consumer deduplicates on event id."""
    await _event("booking.expired", {"booking_id": 2, "user_id": world.users[0]})
    assert await relay_once() == 1
    await execute("UPDATE outbox_events SET sent_at = NULL")

    assert await relay_once() == 1
    assert await scalar("SELECT count(*) FROM notifications") == 1


async def test_concurrent_relays_deliver_each_event_once(client, world):
    for i in range(60):
        await _event("booking.expired", {"booking_id": i, "user_id": world.users[i % 2]})

    async def replica() -> int:
        total = 0
        while n := await relay_once(batch_size=7):
            total += n
        return total

    assert sum(await asyncio.gather(*[replica() for _ in range(3)])) == 60
    assert await scalar("SELECT count(*) FROM notifications") == 60
    assert await scalar("SELECT count(DISTINCT event_id) FROM notifications") == 60


async def test_a_bad_event_is_retried_with_backoff_and_does_not_block_others(client, world):
    bad = await _event("booking.expired", {"booking_id": 999_999})  # no user, no booking
    good = await _event("booking.expired", {"booking_id": 1, "user_id": world.users[0]})

    assert await relay_once() == 1

    row = (await rows("SELECT sent_at, attempts, last_error, next_attempt_at > now() "
                      "FROM outbox_events WHERE id = :i", i=bad))[0]
    assert row[0] is None and row[1] == 1 and "no recipient" in row[2] and row[3] is True
    assert await rows("SELECT event_id FROM notifications") == [(good,)]
    assert await relay_once() == 0  # not due yet

    await execute("UPDATE outbox_events SET next_attempt_at = now()")
    assert await relay_once() == 0
    assert await scalar("SELECT attempts FROM outbox_events WHERE id = :i", i=bad) == 2


def test_backoff_grows_and_is_capped():
    assert [backoff_seconds(n) for n in (1, 2, 3, 4)] == [2, 4, 8, 16]
    assert backoff_seconds(30) == 300


async def test_recipient_is_looked_up_when_the_payload_has_no_user(client, world):
    bid = await world.insert_booking(world.users[1], world.trip_id, world.seats[0], 0, 2)
    await _event("booking.expired", {"booking_id": bid})
    assert await relay_once() == 1
    assert await rows("SELECT user_id FROM notifications") == [(world.users[1],)]


async def test_silent_and_unknown_events_are_acknowledged_without_notification(client, world):
    await _event("trip.cancelled", {"trip_id": 1, "bookings": []})
    await _event("future.event", {"booking_id": 1, "user_id": world.users[0]})
    assert await relay_once() == 2
    assert await scalar("SELECT count(*) FROM notifications") == 0


async def test_payment_and_trip_cancellation_reach_the_user(client, world, gateway):
    """End to end through the real endpoints: pay -> confirmation; admin cancels the trip ->
    the passenger is told about the cancellation and the 100 % refund."""
    booking = await hold(client, world)
    assert (await pay(client, world, booking["id"])).status_code == 200
    r = await client.post(f"/admin/trips/{world.trip_id}/cancel",
                          headers=token(world.users[2], "ADMIN"))
    assert r.status_code == 200

    assert await relay_once() == 3  # booking.confirmed, booking.cancelled, trip.cancelled

    inbox = (await client.get("/me/notifications", headers=token(world.users[0]))).json()
    assert [n["subject"] for n in inbox["items"]] == [
        f"Trip cancelled: booking #{booking['id']}", f"Booking #{booking['id']} confirmed"]
    assert "8000.00 KZT (100%)" in inbox["items"][0]["body"]
