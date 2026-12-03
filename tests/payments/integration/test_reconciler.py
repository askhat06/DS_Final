"""A replica dies in the middle of a payment: the reconciler finishes the job.

A "crash" is simulated by running only the first step(s) of the flow and then ageing the
PENDING row past `payment_reconcile_after_seconds`, exactly what a killed replica leaves.
"""
from app.core.db import SessionLocal
from app.payments import service
from app.payments.reconciler import reconcile_pending
from tests.payments.integration.fixtures import execute, hold, pay, rows, scalar

AGE = 60


async def _start(world, booking_id: int) -> service.Attempt:
    async with SessionLocal() as s, s.begin():
        return await service.start_attempt(s, world.users[0], booking_id)


async def _age_pending() -> None:
    await execute("UPDATE payments SET updated_at = now() - interval '5 minutes' "
                  "WHERE status = 'PENDING'")


async def test_crash_after_the_gateway_charged_confirms_the_booking(client, world, gateway):
    booking = await hold(client, world)
    attempt = await _start(world, booking["id"])
    await gateway.client.charge(attempt.gateway_ref, attempt.amount, "tok_visa")
    await _age_pending()  # ...and the replica died before step 3

    assert await reconcile_pending(gateway.client, older_than_seconds=AGE) == 1

    assert await rows("SELECT status FROM payments") == [("SUCCEEDED",)]
    assert await rows("SELECT status FROM bookings") == [("CONFIRMED",)]
    assert {s for (s,) in await rows("SELECT status FROM tickets")} == {"CONFIRMED"}
    assert [t for (t,) in await rows("SELECT type FROM outbox_events")] == ["booking.confirmed"]
    assert len(gateway.state.charges) == 1


async def test_crash_before_the_gateway_call_fails_the_attempt_quietly(client, world, gateway):
    booking = await hold(client, world)
    await _start(world, booking["id"])
    await _age_pending()

    assert await reconcile_pending(gateway.client, older_than_seconds=AGE) == 1

    assert await rows("SELECT status FROM payments") == [("FAILED",)]
    assert await rows("SELECT status FROM bookings") == [("HELD",)]
    assert await scalar("SELECT count(*) FROM outbox_events") == 0  # nothing to tell the user

    r = await pay(client, world, booking["id"])  # the user simply pays again
    assert r.status_code == 200 and len(gateway.approved) == 1


async def test_crash_after_charge_but_booking_expired_meanwhile_is_refunded(client, world,
                                                                            gateway):
    booking = await hold(client, world)
    attempt = await _start(world, booking["id"])
    await gateway.client.charge(attempt.gateway_ref, attempt.amount, "tok_visa")
    await execute("UPDATE bookings SET status = 'EXPIRED'")
    await execute("UPDATE tickets SET status = 'EXPIRED'")
    await _age_pending()

    assert await reconcile_pending(gateway.client, older_than_seconds=AGE) == 1

    assert await rows("SELECT kind, status FROM payments ORDER BY id") == [
        ("CHARGE", "SUCCEEDED"), ("REFUND", "SUCCEEDED")]
    assert len(gateway.state.refunds) == 1


async def test_declined_charge_found_by_reconciler(client, world, gateway):
    booking = await hold(client, world)
    attempt = await _start(world, booking["id"])
    await gateway.client.charge(attempt.gateway_ref, attempt.amount, "tok_declined")
    await _age_pending()

    assert await reconcile_pending(gateway.client, older_than_seconds=AGE) == 1
    assert await rows("SELECT status FROM payments") == [("FAILED",)]
    assert [t for (t,) in await rows("SELECT type FROM outbox_events")] == ["payment.failed"]


async def test_fresh_pending_rows_are_left_to_their_request(client, world, gateway):
    booking = await hold(client, world)
    await _start(world, booking["id"])  # updated_at = now(): a live request may own it

    assert await reconcile_pending(gateway.client, older_than_seconds=AGE) == 0
    assert await rows("SELECT status FROM payments") == [("PENDING",)]
    assert gateway.state.charge_calls == 0


async def test_client_retry_reclaims_a_stale_row_before_the_reconciler(client, world, gateway):
    booking = await hold(client, world)
    await _start(world, booking["id"])
    await _age_pending()

    r = await pay(client, world, booking["id"])  # reuses and refreshes the PENDING row
    assert r.status_code == 200

    assert await reconcile_pending(gateway.client, older_than_seconds=AGE) == 0
    assert await rows("SELECT status FROM payments") == [("SUCCEEDED",)]


async def test_reconciler_backs_off_when_the_row_was_refreshed(client, world, gateway,
                                                               monkeypatch):
    """The locked re-check in finalize: candidate read while stale, but a client retry
    refreshes the row before the reconciler locks it -> the reconciler does nothing."""
    booking = await hold(client, world)
    await _start(world, booking["id"])
    await _age_pending()
    real_get = gateway.client.get_charge

    async def get_then_client_retries(ref):
        result = await real_get(ref)
        await execute("UPDATE payments SET updated_at = now()")
        return result

    monkeypatch.setattr(gateway.client, "get_charge", get_then_client_retries)
    assert await reconcile_pending(gateway.client, older_than_seconds=AGE) == 0
    assert await rows("SELECT status FROM payments") == [("PENDING",)]


async def test_gateway_down_postpones_reconciliation(client, world, gateway):
    booking = await hold(client, world)
    await _start(world, booking["id"])
    await _age_pending()
    gateway.faults(fail_next=10)

    assert await reconcile_pending(gateway.client, older_than_seconds=AGE) == 0
    assert await rows("SELECT status FROM payments") == [("PENDING",)]

    gateway.faults()
    assert await reconcile_pending(gateway.client, older_than_seconds=AGE) == 1


async def test_pending_refund_is_resent(client, world, gateway, monkeypatch):
    booking = await hold(client, world)
    real_charge = gateway.client.charge

    async def charge_expire_and_break_gateway(ref, amount, method):
        result = await real_charge(ref, amount, method)
        await execute("UPDATE bookings SET status = 'EXPIRED'")
        await execute("UPDATE tickets SET status = 'EXPIRED'")
        gateway.faults(fail_next=10)
        return result

    monkeypatch.setattr(gateway.client, "charge", charge_expire_and_break_gateway)
    assert (await pay(client, world, booking["id"])).status_code == 409
    assert await rows("SELECT kind, status FROM payments ORDER BY id") == [
        ("CHARGE", "SUCCEEDED"), ("REFUND", "PENDING")]

    gateway.faults()
    await _age_pending()
    assert await reconcile_pending(gateway.client, older_than_seconds=AGE) == 1

    assert await rows("SELECT kind, status FROM payments ORDER BY id") == [
        ("CHARGE", "SUCCEEDED"), ("REFUND", "SUCCEEDED")]
    assert len(gateway.state.refunds) == 1
    assert "payment.refunded" in {t for (t,) in await rows("SELECT type FROM outbox_events")}
