"""A slow request whose Idempotency-Key was taken over by a retry (stale after 60 s).

The overtaken request must neither delete the new owner's key nor store its own result;
its work rolls back, so the work is done exactly once, by the new owner.
"""
import pytest
from sqlalchemy import text

from app.core import idempotency
from app.core.db import SessionLocal
from tests.payments.integration.fixtures import execute, rows, scalar

U_KEY = "slow-key"


async def _age_key() -> None:
    await execute("UPDATE idempotency_keys SET created_at = now() - interval '5 minutes'")


async def test_a_retry_takes_over_a_stale_key_with_a_new_token(client, world):
    u = world.users[0]
    first = await idempotency.claim(u, U_KEY, "h")
    await _age_key()

    second = await idempotency.claim(u, U_KEY, "h")

    assert first.token is not None and second.token is not None
    assert second.token != first.token and second.replay is None


async def test_overtaken_request_cannot_delete_the_new_owners_key(client, world):
    u = world.users[0]
    old = await idempotency.claim(u, U_KEY, "h")
    await _age_key()
    new = await idempotency.claim(u, U_KEY, "h")

    await idempotency.release(u, U_KEY, old.token)  # the slow request finally fails

    assert await rows("SELECT status FROM idempotency_keys") == [("IN_PROGRESS",)]
    await idempotency.release(u, U_KEY, new.token)  # the owner itself still can
    assert await scalar("SELECT count(*) FROM idempotency_keys") == 0


async def test_overtaken_request_cannot_store_its_result(client, world):
    u = world.users[0]
    old = await idempotency.claim(u, U_KEY, "h")
    await _age_key()
    new = await idempotency.claim(u, U_KEY, "h")

    with pytest.raises(idempotency.KeyTakenOver):
        async with SessionLocal() as s, s.begin():
            await idempotency.mark_done(s, u, U_KEY, old.token, 200, {"who": "old"})

    async with SessionLocal() as s, s.begin():
        await idempotency.mark_done(s, u, U_KEY, new.token, 200, {"who": "new"})
    assert (await idempotency.claim(u, U_KEY, "h")).replay == (200, {"who": "new"})


async def test_overtaken_work_is_rolled_back_not_committed_twice(client, world):
    """execute(): the slow request's work runs, but a retry takes the key over before it
    commits. Its transaction must roll back (409), leaving the key to the new owner."""
    u = world.users[0]
    new_token = None

    async def slow_work(s):
        nonlocal new_token
        await s.execute(text("INSERT INTO outbox_events (aggregate_id, type, payload) "
                             "VALUES (1, 'test.work', '{}')"))
        await _age_key()  # ...this request stalled past the stale threshold
        new_token = (await idempotency.claim(u, U_KEY, idempotency.request_hash(
            "POST", "/x", {}))).token  # and a retry took the key over
        return 200, {"done": True}

    with pytest.raises(idempotency.KeyTakenOver):
        await idempotency.execute(user_id=u, key=U_KEY, method="POST", path="/x", body={},
                                  work=slow_work)

    assert await scalar("SELECT count(*) FROM outbox_events") == 0  # work rolled back
    assert new_token is not None
    assert await rows("SELECT status FROM idempotency_keys") == [("IN_PROGRESS",)]
