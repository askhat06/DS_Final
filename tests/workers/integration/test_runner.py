"""The background loops: resilient to failing passes, run end-to-end inside a replica."""
import asyncio

from app.core import idempotency
from app.core.config import get_settings
from app.workers import runner
from tests.payments.integration.fixtures import execute, rows, scalar


async def test_a_failing_pass_does_not_kill_the_loop():
    calls = 0

    async def flaky() -> int:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("database blip")
        return 0

    stop = asyncio.Event()
    task = asyncio.create_task(runner._loop(runner.Job("flaky", 0.01, flaky), stop))
    for _ in range(200):
        if calls >= 3:
            break
        await asyncio.sleep(0.01)
    stop.set()
    await asyncio.wait_for(task, timeout=1)
    assert calls >= 3


async def test_workers_expire_and_notify_end_to_end(client, world, gateway):
    """Real Workers with tiny intervals: a lapsed hold becomes EXPIRED and the user gets
    a notification, with no test code calling the jobs directly."""
    settings = get_settings().model_copy(update={
        "hold_expiry_interval_seconds": 0.05, "outbox_relay_interval_seconds": 0.05,
        "reconcile_interval_seconds": 0.05, "idempotency_purge_interval_seconds": 0.05})
    bid = await world.insert_booking(world.users[0], world.trip_id, world.seats[0], 0, 2,
                                     status="HELD", held_for_s=-1)
    workers = runner.Workers(settings)
    workers.start()
    try:
        for _ in range(100):
            if await scalar("SELECT count(*) FROM notifications"):
                break
            await asyncio.sleep(0.05)
    finally:
        await workers.stop()

    assert await rows("SELECT status FROM bookings WHERE id = :b", b=bid) == [("EXPIRED",)]
    assert await rows("SELECT user_id, subject FROM notifications") == [
        (world.users[0], f"Hold expired: booking #{bid}")]


async def test_idempotency_keys_older_than_ttl_are_purged(client, world):
    await execute("""INSERT INTO idempotency_keys (user_id, key, request_hash, status, created_at)
                     VALUES (:u, 'old', 'h', 'DONE', now() - interval '25 hours'),
                            (:u, 'new', 'h', 'DONE', now() - interval '1 hour')""",
                  u=world.users[0])
    assert await idempotency.purge_expired(24) == 1
    assert await rows("SELECT key FROM idempotency_keys") == [("new",)]
