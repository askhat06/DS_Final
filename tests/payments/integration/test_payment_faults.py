"""NFR-2 exactly-once payment under gateway faults, client retries and races.

Fault injection uses the real payment-mock: `fail_next` (503 before doing anything),
`timeout_next` (the charge IS recorded, then the reply is lost) and wrapped gateway calls
that change the booking while the request is "at the gateway".
"""
import asyncio
from decimal import Decimal

from app.payments import gateway as gateway_module
from app.payments.gateway import GatewayRejected
from tests.booking.integration.conftest import token
from tests.payments.integration.fixtures import execute, hold, pay, rows, scalar


async def _money_in_db() -> Decimal:
    """Net amount we hold for the user: succeeded charges minus succeeded refunds."""
    return await scalar("""SELECT COALESCE(SUM(CASE kind WHEN 'CHARGE' THEN amount
                                                    ELSE -amount END), 0)
                           FROM payments WHERE status = 'SUCCEEDED'""")


async def test_lost_reply_is_retried_inside_the_request_and_charged_once(client, world, gateway):
    booking = await hold(client, world)
    gateway.faults(timeout_next=1)  # first charge goes through, its reply never arrives

    r = await pay(client, world, booking["id"])

    assert r.status_code == 200 and r.json()["booking_status"] == "CONFIRMED"
    assert gateway.state.charge_calls == 2  # original + automatic retry, same reference
    assert len(gateway.state.charges) == 1 and len(gateway.approved) == 1
    assert await rows("SELECT status FROM payments") == [("SUCCEEDED",)]


async def test_all_replies_lost_then_client_retry_charges_exactly_once(client, world, gateway):
    """The money moved during a request that ended in 503. The client's retry with the same
    Idempotency-Key reuses the same PENDING payment and gateway reference, so the gateway
    replays the original approval instead of charging a second time."""
    booking = await hold(client, world)
    gateway.faults(timeout_next=3)  # every attempt of the first request: charged, reply lost

    first = await pay(client, world, booking["id"], key="retry-me")
    assert first.status_code == 503
    assert first.json()["detail"]["code"] == "payment_gateway_unavailable"
    assert first.headers["Retry-After"] == "5"
    assert len(gateway.approved) == 1  # the gateway did charge
    assert await rows("SELECT status FROM payments") == [("PENDING",)]
    assert await rows("SELECT status FROM bookings") == [("HELD",)]
    assert await scalar("SELECT count(*) FROM idempotency_keys") == 0  # retry allowed

    second = await pay(client, world, booking["id"], key="retry-me")

    assert second.status_code == 200
    assert len(gateway.state.charges) == 1 and len(gateway.approved) == 1
    assert await rows("SELECT status, gateway_ref FROM payments") == [
        ("SUCCEEDED", second.json()["gateway_ref"])]
    assert await rows("SELECT status FROM bookings") == [("CONFIRMED",)]


async def test_gateway_down_then_recovered(client, world, gateway):
    booking = await hold(client, world)
    gateway.faults(fail_next=3)  # 503 on every attempt, nothing charged

    assert (await pay(client, world, booking["id"], key="k")).status_code == 503
    assert gateway.state.charges == {}
    pending_ref = (await rows("SELECT gateway_ref FROM payments"))[0][0]

    r = await pay(client, world, booking["id"], key="k")

    assert r.status_code == 200 and r.json()["gateway_ref"] == pending_ref
    assert await scalar("SELECT count(*) FROM payments") == 1


async def test_retry_with_a_new_key_after_503_still_reuses_the_reference(client, world, gateway):
    booking = await hold(client, world)
    gateway.faults(timeout_next=3)
    assert (await pay(client, world, booking["id"], key="a")).status_code == 503

    r = await pay(client, world, booking["id"], key="b")  # a careless client: new key

    assert r.status_code == 200
    assert len(gateway.approved) == 1 and await scalar("SELECT count(*) FROM payments") == 1


async def test_n_retries_with_one_key_give_identical_responses(client, world, gateway):
    booking = await hold(client, world)
    responses = [await pay(client, world, booking["id"], key="same") for _ in range(5)]
    assert {r.status_code for r in responses} == {200}
    assert all(r.json() == responses[0].json() for r in responses)
    assert await scalar("SELECT count(*) FROM payments") == 1
    assert gateway.state.charge_calls == 1  # replays never reach the gateway


async def test_concurrent_duplicates_with_one_key(client, world, gateway):
    booking = await hold(client, world)
    rs = await asyncio.gather(*[pay(client, world, booking["id"], key="dup") for _ in range(10)])
    codes = [r.status_code for r in rs]
    assert codes.count(200) >= 1 and set(codes) <= {200, 409}
    assert await scalar("SELECT count(*) FROM payments") == 1
    assert len(gateway.approved) == 1


async def test_concurrent_payments_with_different_keys_charge_once(client, world, gateway):
    booking = await hold(client, world)
    rs = await asyncio.gather(*[pay(client, world, booking["id"], key=f"k{i}")
                                for i in range(10)])
    codes = [r.status_code for r in rs]
    assert codes.count(200) >= 1 and set(codes) <= {200, 409}
    assert {r.json()["detail"]["code"] for r in rs if r.status_code == 409} <= {
        "booking_already_paid"}
    assert await scalar("SELECT count(*) FROM payments WHERE status = 'SUCCEEDED'") == 1
    assert len(gateway.approved) == 1
    assert gateway.approved[0].amount == Decimal("8000.00")


async def test_payment_racing_cancellation_never_keeps_money(client, world, gateway):
    """Pay and cancel the same booking at once, many times. Whatever the interleaving, the
    booking ends CANCELLED and the user's money is returned (trip is 72 h away: 100 %)."""
    for i in range(8):
        booking = await hold(client, world, seats=[world.seats[i]])
        h = token(world.users[0])
        r_pay, r_cancel = await asyncio.gather(
            pay(client, world, booking["id"], key=f"race-{i}"),
            client.post(f"/bookings/{booking['id']}/cancel", headers=h))
        assert r_cancel.status_code == 200, r_cancel.text
        assert r_pay.status_code in (200, 409), r_pay.text
        assert await scalar("SELECT status FROM bookings WHERE id = :b",
                            b=booking["id"]) == "CANCELLED"
    assert await _money_in_db() == 0
    assert await scalar("SELECT count(*) FROM payments WHERE status = 'PENDING'") == 0


async def test_hold_expired_while_at_the_gateway_is_refunded(client, world, gateway,
                                                             monkeypatch):
    booking = await hold(client, world)
    real_charge = gateway.client.charge

    async def charge_then_expire(ref, amount, method):
        result = await real_charge(ref, amount, method)
        # the expiry worker (or a competing hold) expires the booking meanwhile
        await execute("UPDATE tickets SET status = 'EXPIRED'")
        await execute("UPDATE bookings SET status = 'EXPIRED'")
        return result

    monkeypatch.setattr(gateway.client, "charge", charge_then_expire)
    r = await pay(client, world, booking["id"])

    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["code"] == "booking_not_payable" and detail["refund_amount"] == "8000.00"
    assert await rows("SELECT kind, status, gateway_ref FROM payments ORDER BY id") == [
        ("CHARGE", "SUCCEEDED", "chg_1"), ("REFUND", "SUCCEEDED", "rfd_chg_1")]
    assert len(gateway.state.refunds) == 1 and await _money_in_db() == 0
    assert "payment.refunded" in {t for (t,) in await rows("SELECT type FROM outbox_events")}

    replay = await pay(client, world, booking["id"])  # the outcome is cached
    assert replay.status_code == 409 and replay.json() == r.json()
    assert len(gateway.state.refunds) == 1


async def test_hold_lapsing_but_not_yet_expired_is_still_confirmed(client, world, gateway,
                                                                   monkeypatch):
    """hold_expires_at passed during the gateway call, but nobody expired the booking: its
    HELD tickets still own the seats, so the paid booking is confirmed, not refunded."""
    booking = await hold(client, world)
    real_charge = gateway.client.charge

    async def charge_slowly(ref, amount, method):
        result = await real_charge(ref, amount, method)
        await execute("UPDATE bookings SET hold_expires_at = now() - interval '1 second'")
        return result

    monkeypatch.setattr(gateway.client, "charge", charge_slowly)
    r = await pay(client, world, booking["id"])
    assert r.status_code == 200 and r.json()["booking_status"] == "CONFIRMED"


async def test_refund_failure_is_left_pending_for_the_reconciler(client, world, gateway,
                                                                 monkeypatch):
    booking = await hold(client, world)
    real_charge = gateway.client.charge

    async def charge_expire_and_break_gateway(ref, amount, method):
        result = await real_charge(ref, amount, method)
        await execute("UPDATE bookings SET status = 'EXPIRED'")
        await execute("UPDATE tickets SET status = 'EXPIRED'")
        gateway.faults(fail_next=10)
        return result

    monkeypatch.setattr(gateway.client, "charge", charge_expire_and_break_gateway)
    r = await pay(client, world, booking["id"])

    assert r.status_code == 409
    assert await rows("SELECT kind, status FROM payments ORDER BY id") == [
        ("CHARGE", "SUCCEEDED"), ("REFUND", "PENDING")]


async def test_gateway_rejecting_the_request_is_502_and_retryable(client, world, gateway,
                                                                  monkeypatch):
    booking = await hold(client, world)

    async def reject(*_):
        raise GatewayRejected("HTTP 400")

    monkeypatch.setattr(gateway.client, "charge", reject)
    r = await pay(client, world, booking["id"], key="k")
    assert r.status_code == 502 and r.json()["detail"]["code"] == "payment_gateway_error"
    assert await scalar("SELECT count(*) FROM idempotency_keys") == 0

    monkeypatch.undo()
    gateway_module.set_gateway(gateway.client)
    assert (await pay(client, world, booking["id"], key="k")).status_code == 200
