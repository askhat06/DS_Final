"""FR-7 happy path, validation, ownership and business rules for POST /bookings/{id}/payment."""
from decimal import Decimal

from tests.booking.integration.conftest import token
from tests.payments.integration.fixtures import execute, hold, pay, rows, scalar


async def test_pay_confirms_booking_tickets_and_writes_outbox(client, world, gateway):
    booking = await hold(client, world, seats=[world.seats[0], world.seats[1]])
    assert booking["status"] == "HELD" and booking["total_amount"] == "16000.00"

    r = await pay(client, world, booking["id"])

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "SUCCEEDED" and body["booking_status"] == "CONFIRMED"
    assert body["amount"] == "16000.00" and body["booking_id"] == booking["id"]
    assert body["gateway_ref"] == f"chg_{body['payment_id']}" and body["decline_reason"] is None

    assert await rows("SELECT status, hold_expires_at FROM bookings") == [("CONFIRMED", None)]
    assert {s for (s,) in await rows("SELECT status FROM tickets")} == {"CONFIRMED"}
    assert await rows("SELECT kind, status, amount FROM payments") == [
        ("CHARGE", "SUCCEEDED", Decimal("16000.00"))]
    events = await rows("SELECT type, aggregate_id, payload FROM outbox_events")
    assert [(t, a) for t, a, _ in events] == [("booking.confirmed", booking["id"])]
    assert events[0][2]["user_id"] == world.users[0]
    assert len(gateway.approved) == 1 and gateway.approved[0].amount == Decimal("16000.00")


async def test_amount_is_the_booking_total_for_the_segment(client, world, gateway):
    booking = await hold(client, world, frm="B", to="C")  # one leg, 3000
    r = await pay(client, world, booking["id"])
    assert r.status_code == 200 and r.json()["amount"] == "3000.00"


async def test_idempotency_key_is_required(client, world, gateway):
    booking = await hold(client, world)
    r = await client.post(f"/bookings/{booking['id']}/payment", headers=token(world.users[0]))
    assert r.status_code == 400
    assert any(e["field"].endswith("Idempotency-Key") for e in r.json()["errors"])
    assert await scalar("SELECT count(*) FROM payments") == 0


async def test_requires_authentication(client, world, gateway):
    booking = await hold(client, world)
    r = await client.post(f"/bookings/{booking['id']}/payment",
                          headers={"Idempotency-Key": "k"})
    assert r.status_code == 401


async def test_cannot_pay_someone_elses_booking(client, world, gateway):
    booking = await hold(client, world, user=0)
    r = await pay(client, world, booking["id"], user=1)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "booking_not_found"
    assert await scalar("SELECT count(*) FROM payments") == 0
    assert gateway.state.charge_calls == 0


async def test_unknown_booking_is_404(client, world, gateway):
    r = await pay(client, world, 999_999)
    assert r.status_code == 404


async def test_paid_booking_cannot_be_charged_again_with_a_new_key(client, world, gateway):
    booking = await hold(client, world)
    assert (await pay(client, world, booking["id"], key="first")).status_code == 200

    r = await pay(client, world, booking["id"], key="second")

    assert r.status_code == 409 and r.json()["detail"]["code"] == "booking_already_paid"
    assert len(gateway.approved) == 1
    assert await scalar("SELECT count(*) FROM payments WHERE kind = 'CHARGE'") == 1


async def test_expired_hold_cannot_be_paid_and_key_is_released(client, world, gateway):
    booking = await hold(client, world)
    await execute("UPDATE bookings SET hold_expires_at = now() - interval '1 second'")

    r = await pay(client, world, booking["id"])

    assert r.status_code == 409 and r.json()["detail"]["code"] == "hold_expired"
    assert await scalar("SELECT count(*) FROM payments") == 0
    assert await scalar("SELECT count(*) FROM idempotency_keys") == 0  # failures not cached
    assert gateway.state.charge_calls == 0


async def test_cancelled_or_expired_booking_is_not_payable(client, world, gateway):
    for status in ("CANCELLED", "EXPIRED"):
        bid = await world.insert_booking(world.users[0], world.trip_id, world.seats[0], 0, 2,
                                         status=status)
        r = await pay(client, world, bid, key=f"k-{status}")
        assert r.status_code == 409 and r.json()["detail"]["code"] == "booking_not_payable"
    assert gateway.state.charge_calls == 0


async def test_departed_trip_cannot_be_paid(client, world, gateway):
    trip = await world.add_trip(hours_ahead=-1)
    bid = await world.insert_booking(world.users[0], trip, world.seats[0], 0, 2, status="HELD",
                                     held_for_s=600)
    r = await pay(client, world, bid)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "trip_departed"


async def test_decline_keeps_booking_held_and_a_new_key_can_pay(client, world, gateway):
    booking = await hold(client, world)

    declined = await pay(client, world, booking["id"], key="try-1", method="tok_declined")
    assert declined.status_code == 402
    assert declined.json()["status"] == "FAILED"
    assert declined.json()["decline_reason"] == "card_declined"
    assert declined.json()["booking_status"] == "HELD"
    assert await rows("SELECT status FROM bookings") == [("HELD",)]

    replay = await pay(client, world, booking["id"], key="try-1", method="tok_declined")
    assert replay.status_code == 402 and replay.json() == declined.json()

    ok = await pay(client, world, booking["id"], key="try-2")
    assert ok.status_code == 200 and ok.json()["payment_id"] != declined.json()["payment_id"]

    assert await rows("SELECT status FROM payments ORDER BY id") == [("FAILED",), ("SUCCEEDED",)]
    assert [t for (t,) in await rows("SELECT type FROM outbox_events ORDER BY id")] == [
        "payment.failed", "booking.confirmed"]
    assert len(gateway.approved) == 1


async def test_same_key_with_a_different_body_is_422(client, world, gateway):
    booking = await hold(client, world)
    assert (await pay(client, world, booking["id"], key="k")).status_code == 200
    r = await pay(client, world, booking["id"], key="k", method="tok_mastercard")
    assert r.status_code == 422


async def test_invalid_payment_body_is_400(client, world, gateway):
    booking = await hold(client, world)
    h = {**token(world.users[0]), "Idempotency-Key": "k"}
    for body in ({"payment_method": "visa"}, {"payment_method": "tok_ok", "extra": 1}):
        r = await client.post(f"/bookings/{booking['id']}/payment", json=body, headers=h)
        assert r.status_code == 400, body
    assert gateway.state.charge_calls == 0
