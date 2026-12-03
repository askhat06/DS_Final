"""FR-7: pay for a held booking, exactly once, even under retries, races and crashes.

The flow has three steps, because a network call must never run inside a DB transaction
that holds row locks:

1. `start_attempt` (transaction): lock trip FOR SHARE -> booking FOR UPDATE, check the
   booking is HELD and payable, then create a PENDING charge whose gateway reference is
   `chg_<payment id>`, or REUSE the booking's existing PENDING charge. The partial unique
   index `uq_payments_one_live_charge` allows at most one PENDING-or-SUCCEEDED charge per
   booking, so every retry, duplicate or concurrent request for the booking sends the SAME
   reference to the gateway, and a paid booking can never get a second charge.
2. Gateway call, no locks held. The gateway deduplicates on the reference: N calls with
   one reference = at most one charge.
3. `finalize` (transaction): same lock order, then the payment row FOR UPDATE.
   approved + booking still HELD  -> payment SUCCEEDED, booking and tickets CONFIRMED,
                                     outbox `booking.confirmed`;
   approved + booking no longer HELD (expired / cancelled while we were at the gateway)
                                  -> payment SUCCEEDED and a PENDING refund (compensation);
   declined                       -> payment FAILED, booking stays HELD, outbox `payment.failed`.
   The Idempotency-Key response is stored in this same transaction.

If the process dies between 1 and 3, the PENDING row stays behind; `reconciler.py` asks the
gateway what happened to that reference and runs the same `finalize`.

Lock order is the project-wide one: trip (SHARE) -> booking (UPDATE) -> payment (UPDATE).
All time checks use the database clock (`now()`), never a replica's clock.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.booking import domain
from app.core import idempotency
from app.core.db import SessionLocal
from app.payments.gateway import (
    ChargeResult,
    GatewayRejected,
    GatewayUnavailable,
    PaymentGateway,
)
from app.payments.schemas import PaymentOut, PaymentRequest

log = logging.getLogger(__name__)

PENDING, SUCCEEDED, FAILED = "PENDING", "SUCCEEDED", "FAILED"
RETRY_AFTER_SECONDS = 5
LIVE_CHARGE_INDEX = "uq_payments_one_live_charge"


def _err(status: int, code: str, message: str, headers: dict | None = None) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message}, headers=headers)


@dataclass(frozen=True)
class Attempt:
    payment_id: int
    booking_id: int
    gateway_ref: str
    amount: Decimal


@dataclass(frozen=True)
class PendingRefund:
    payment_id: int
    reference: str
    charge_reference: str
    amount: Decimal


@dataclass
class Outcome:
    code: int
    body: dict[str, Any]
    refund: PendingRefund | None = field(default=None)


async def _outbox(s: AsyncSession, aggregate_id: int, event_type: str, payload: dict) -> None:
    await s.execute(
        text("INSERT INTO outbox_events (aggregate_id, type, payload) "
             "VALUES (:a, :t, CAST(:p AS jsonb))"),
        {"a": aggregate_id, "t": event_type, "p": json.dumps(payload, default=str)})


async def _lock_trip_and_booking(s: AsyncSession, booking_id: int):
    """trip FOR SHARE, then booking FOR UPDATE (same order as holds and trip cancel)."""
    trip_id = (await s.execute(
        text("SELECT trip_id FROM tickets WHERE booking_id = :b LIMIT 1"),
        {"b": booking_id})).scalar_one_or_none()
    if trip_id is None:
        return None, None
    trip = (await s.execute(
        text("SELECT id, status, departure_at > now() AS upcoming FROM trips "
             "WHERE id = :t FOR SHARE"), {"t": trip_id})).one()
    booking = (await s.execute(
        text("SELECT id, user_id, status, total_amount, "
             "       hold_expires_at IS NOT NULL AND hold_expires_at > now() AS hold_live "
             "FROM bookings WHERE id = :b FOR UPDATE"), {"b": booking_id})).one()
    return trip, booking


def _violated_constraint(exc: IntegrityError) -> str | None:
    """Name of the constraint/index behind an IntegrityError (asyncpg exposes it)."""
    for obj in (exc.orig, getattr(exc.orig, "__cause__", None)):
        name = getattr(obj, "constraint_name", None)
        if name:
            return str(name)
    return None


async def _live_charge(s: AsyncSession, booking_id: int):
    """The booking's PENDING or SUCCEEDED charge (at most one exists), locked."""
    return (await s.execute(
        text("SELECT id, gateway_ref, amount, status FROM payments "
             "WHERE booking_id = :b AND kind = 'CHARGE' AND status IN ('PENDING', 'SUCCEEDED') "
             "FOR UPDATE"), {"b": booking_id})).one_or_none()


async def _reuse_or_refuse(s: AsyncSession, booking_id: int, live) -> Attempt:
    if live is None or live.status == SUCCEEDED:
        # Booking still HELD although a charge succeeded: never charge it a second time.
        raise _err(409, "booking_already_paid", "Booking is already paid")
    # A previous attempt may already have reached the gateway: finish THAT charge (same
    # reference) instead of starting a new one. Touching updated_at tells the reconciler
    # that a live request owns the row again.
    await s.execute(text("UPDATE payments SET updated_at = now() WHERE id = :p"),
                    {"p": live.id})
    return Attempt(live.id, booking_id, live.gateway_ref, Decimal(live.amount))


async def start_attempt(s: AsyncSession, user_id: int, booking_id: int) -> Attempt:
    trip, b = await _lock_trip_and_booking(s, booking_id)
    if b is None or b.user_id != user_id:  # 404 for foreign bookings: do not leak existence
        raise _err(404, "booking_not_found", "Booking not found")
    if b.status == domain.CONFIRMED:
        raise _err(409, "booking_already_paid", "Booking is already paid")
    if b.status != domain.HELD:
        raise _err(409, "booking_not_payable", f"Booking is {b.status}")

    live = await _live_charge(s, booking_id)
    if live is not None:
        return await _reuse_or_refuse(s, booking_id, live)

    if trip.status != domain.TRIP_SCHEDULED:
        raise _err(409, "trip_not_bookable", f"Trip is {trip.status}")
    if not trip.upcoming:
        raise _err(409, "trip_departed", "Trip has already departed")
    if not b.hold_live:
        raise _err(409, "hold_expired", "The seat hold has expired; book the seats again")

    try:
        async with s.begin_nested():  # savepoint: a violation must not abort the transaction
            row = (await s.execute(
                text("""WITH n AS (SELECT nextval(pg_get_serial_sequence('payments', 'id')) AS id)
                        INSERT INTO payments (id, booking_id, kind, amount, status, gateway_ref)
                        SELECT n.id, :b, 'CHARGE', :a, 'PENDING', 'chg_' || n.id FROM n
                        RETURNING id, gateway_ref, amount"""),
                {"b": booking_id, "a": b.total_amount})).one()
    except IntegrityError as exc:
        # The booking lock normally makes this unreachable; if a live charge appeared anyway
        # (a write that bypassed this path, or a bug), the index refused the second one.
        # Answer like a retry would - reuse it, or 409 if it already succeeded - never 500.
        if _violated_constraint(exc) != LIVE_CHARGE_INDEX:
            raise
        log.warning("live-charge index prevented a second charge for booking %s", booking_id)
        return await _reuse_or_refuse(s, booking_id, await _live_charge(s, booking_id))
    return Attempt(row.id, booking_id, row.gateway_ref, Decimal(row.amount))


def _payment_body(p, booking_status: str, decline_reason: str | None = None) -> dict:
    return PaymentOut(
        payment_id=p.id, booking_id=p.booking_id, status=p.status, amount=p.amount,
        gateway_ref=p.gateway_ref, booking_status=booking_status,
        decline_reason=decline_reason, created_at=p.created_at,
    ).model_dump(mode="json")


def _not_payable_body(booking_id: int, status: str, refunded: Decimal) -> dict:
    return {"detail": {
        "code": "booking_not_payable",
        "message": f"Booking became {status} before the payment completed; "
                   f"the charge of {refunded} is being refunded",
        "booking_id": booking_id, "refund_amount": str(refunded)}}


async def finalize(s: AsyncSession, payment_id: int, result: ChargeResult | None, *,
                   stale_after_seconds: int | None = None) -> Outcome | None:
    """Apply the gateway's answer to a PENDING charge. Safe to call more than once.

    `result=None` means the gateway has no record of the reference (never charged).
    With `stale_after_seconds` (reconciler) nothing is done unless the row is still PENDING
    and untouched for that long; the method then returns None.
    """
    booking_id = (await s.execute(text("SELECT booking_id FROM payments WHERE id = :p"),
                                  {"p": payment_id})).scalar_one()
    _, b = await _lock_trip_and_booking(s, booking_id)
    p = (await s.execute(
        text("""SELECT id, booking_id, status, amount, gateway_ref, created_at,
                       updated_at < now() - make_interval(secs => :stale) AS stale
                FROM payments WHERE id = :p FOR UPDATE"""),
        {"p": payment_id, "stale": stale_after_seconds or 0})).one()

    if stale_after_seconds is not None and (p.status != PENDING or not p.stale):
        return None  # finished meanwhile, or a live request owns it again

    if p.status == SUCCEEDED:  # a concurrent request sharing this charge finished first
        if b.status == domain.CONFIRMED:
            return Outcome(200, _payment_body(p, b.status))
        return Outcome(409, _not_payable_body(booking_id, b.status, Decimal(p.amount)))
    if p.status == FAILED:
        if result is not None and result.approved:
            # Defensive: the gateway took money for an attempt we had already given up on.
            # Never keep it; refund it.
            return await _compensate(s, p, b.status)
        return Outcome(402, _payment_body(p, b.status,
                                          result.decline_reason if result else None))

    if result is None or not result.approved:
        reason = result.decline_reason if result else "not_charged"
        p = (await s.execute(
            text("""UPDATE payments SET status = 'FAILED', updated_at = now() WHERE id = :p
                    RETURNING id, booking_id, status, amount, gateway_ref, created_at"""),
            {"p": payment_id})).one()
        if result is not None:  # a real decline: tell the user; an abandoned attempt: silent
            await _outbox(s, booking_id, "payment.failed", {
                "booking_id": booking_id, "user_id": b.user_id, "payment_id": p.id,
                "amount": str(p.amount), "reason": reason})
        return Outcome(402, _payment_body(p, b.status, reason))

    if result.amount != Decimal(p.amount):  # cannot happen with an honest gateway
        log.error("gateway amount %s != payment %s amount %s", result.amount, p.id, p.amount)

    p = (await s.execute(
        text("""UPDATE payments SET status = 'SUCCEEDED', updated_at = now() WHERE id = :p
                RETURNING id, booking_id, status, amount, gateway_ref, created_at"""),
        {"p": payment_id})).one()

    if b.status == domain.HELD:
        # Even if hold_expires_at has just passed, the HELD tickets still own the seats:
        # nobody else can hold them until this booking is expired, and we hold its lock.
        await s.execute(text("UPDATE tickets SET status = 'CONFIRMED' "
                             "WHERE booking_id = :b AND status = 'HELD'"), {"b": booking_id})
        await s.execute(text("UPDATE bookings SET status = 'CONFIRMED', hold_expires_at = NULL "
                             "WHERE id = :b"), {"b": booking_id})
        await _outbox(s, booking_id, "booking.confirmed", {
            "booking_id": booking_id, "user_id": b.user_id, "payment_id": p.id,
            "amount": str(p.amount)})
        return Outcome(200, _payment_body(p, domain.CONFIRMED))

    # Lost the race against expiry / cancellation: the money moved but the seats are gone.
    return await _compensate(s, p, b.status)


async def _compensate(s: AsyncSession, p, booking_status: str) -> Outcome:
    """Record a PENDING refund for charge `p`; the caller sends it after commit."""
    booking_id = p.booking_id
    refund = (await s.execute(
        text("""INSERT INTO payments (booking_id, kind, amount, status, gateway_ref)
                VALUES (:b, 'REFUND', :a, 'PENDING', :ref)
                ON CONFLICT (gateway_ref) DO NOTHING
                RETURNING id"""),
        {"b": booking_id, "a": p.amount, "ref": f"rfd_{p.gateway_ref}"})).scalar_one_or_none()
    pending_refund = None
    if refund is not None:
        pending_refund = PendingRefund(refund, f"rfd_{p.gateway_ref}", p.gateway_ref,
                                       Decimal(p.amount))
    return Outcome(409, _not_payable_body(booking_id, booking_status, Decimal(p.amount)),
                   pending_refund)


async def send_refund(gateway: PaymentGateway, refund: PendingRefund) -> bool:
    """Ask the gateway to refund (idempotent by reference) and mark the row SUCCEEDED.
    Returns False if the gateway is unavailable; the reconciler retries later."""
    try:
        await gateway.refund(refund.reference, refund.charge_reference, refund.amount)
    except GatewayUnavailable as exc:
        log.warning("refund %s postponed: %s", refund.reference, exc)
        return False
    async with SessionLocal() as s, s.begin():
        row = (await s.execute(
            text("""UPDATE payments p SET status = 'SUCCEEDED', updated_at = now()
                    FROM bookings b
                    WHERE p.id = :p AND p.status = 'PENDING' AND b.id = p.booking_id
                    RETURNING p.booking_id, b.user_id, p.amount"""),
            {"p": refund.payment_id})).one_or_none()
        if row is not None:
            await _outbox(s, row.booking_id, "payment.refunded", {
                "booking_id": row.booking_id, "user_id": row.user_id,
                "amount": str(row.amount), "reason": "booking_not_payable"})
    return True


async def pay(*, gateway: PaymentGateway, user_id: int, booking_id: int, key: str,
              path: str, req: PaymentRequest) -> tuple[int, dict[str, Any]]:
    """Run the whole flow behind an Idempotency-Key and return (status code, body)."""
    claimed = await idempotency.claim(
        user_id, key, idempotency.request_hash("POST", path, req.model_dump(mode="json")))
    if claimed.replay is not None:
        return claimed.replay
    assert claimed.token is not None
    try:
        async with SessionLocal() as s, s.begin():
            attempt = await start_attempt(s, user_id, booking_id)
        try:
            result = await gateway.charge(attempt.gateway_ref, attempt.amount, req.payment_method)
        except GatewayUnavailable as exc:
            # Outcome unknown: the PENDING charge stays, the key is released, and a retry
            # (same or new key) reuses the same gateway reference.
            raise _err(503, "payment_gateway_unavailable",
                       "Payment gateway did not answer; retry with the same Idempotency-Key",
                       headers={"Retry-After": str(RETRY_AFTER_SECONDS)}) from exc
        except GatewayRejected as exc:
            log.error("gateway rejected charge %s: %s", attempt.gateway_ref, exc)
            raise _err(502, "payment_gateway_error", "Payment gateway rejected the request") \
                from exc
        async with SessionLocal() as s, s.begin():
            outcome = await finalize(s, attempt.payment_id, result)
            assert outcome is not None
            await idempotency.mark_done(s, user_id, key, claimed.token, outcome.code,
                                        outcome.body)
    except BaseException:
        await idempotency.release(user_id, key, claimed.token)  # failures are not cached
        raise
    if outcome.refund is not None:
        await send_refund(gateway, outcome.refund)
    return outcome.code, outcome.body
