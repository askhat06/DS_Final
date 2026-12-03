"""FR-3 trip lifecycle: create and cancel (with refunds for paid bookings)."""

import datetime as dt
import json
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.models import TRIP_CANCELLED, TRIP_SCHEDULED, Route, Trip


def _err(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code, detail={"code": code, "message": message})


async def create_trip(s: AsyncSession, route_id: int, bus_id: int,
                      departure_at: dt.datetime) -> Trip:
    if departure_at <= dt.datetime.now(dt.UTC):
        raise _err(400, "departure_in_past", "departure_at must be in the future")
    if await s.get(Route, route_id) is None:
        raise _err(404, "route_not_found", "Route not found")
    bus = (await s.execute(text("SELECT id FROM buses WHERE id = :b"), {"b": bus_id})).first()
    if bus is None:
        raise _err(404, "bus_not_found", "Bus not found")

    trip = Trip(route_id=route_id, bus_id=bus_id, departure_at=departure_at,
                status=TRIP_SCHEDULED)
    s.add(trip)
    await s.commit()
    return trip


async def cancel_trip(s: AsyncSession, trip_id: int) -> dict:
    """Cancel a trip and every live booking on it in ONE transaction.

    Lock order (agreed in docs/booking-core.md): trip row FOR UPDATE first, so new holds
    (which take the trip FOR SHARE) wait; then the bookings FOR UPDATE in ascending id,
    so a concurrent single-booking cancel or payment either finishes first or sees CANCELLED.
    Paid (CONFIRMED) bookings get a 100% refund: the operator cancelled, not the passenger.
    """
    trip = (await s.execute(
        text("SELECT id, status FROM trips WHERE id = :t FOR UPDATE"), {"t": trip_id},
    )).one_or_none()
    if trip is None:
        raise _err(404, "trip_not_found", "Trip not found")
    if trip.status != TRIP_SCHEDULED:
        raise _err(409, "trip_not_cancellable", f"Trip is already {trip.status}")

    bookings = (await s.execute(text("""
        SELECT id, user_id, status, total_amount FROM bookings
        WHERE id IN (SELECT booking_id FROM tickets WHERE trip_id = :t)
          AND status IN ('HELD', 'CONFIRMED')
        ORDER BY id
        FOR UPDATE"""), {"t": trip_id})).all()
    ids = [b.id for b in bookings]

    await s.execute(text("UPDATE trips SET status = :st WHERE id = :t"),
                    {"st": TRIP_CANCELLED, "t": trip_id})
    if ids:
        await s.execute(text("""UPDATE tickets SET status = 'CANCELLED'
                                WHERE booking_id = ANY(:ids)
                                  AND status IN ('HELD', 'CONFIRMED')"""), {"ids": ids})
        await s.execute(text("""UPDATE bookings SET status = 'CANCELLED', hold_expires_at = NULL
                                WHERE id = ANY(:ids)"""), {"ids": ids})

    refund_total = Decimal("0.00")
    refunded = 0
    for b in bookings:
        paid = b.status == "CONFIRMED"
        amount = Decimal(b.total_amount) if paid else Decimal("0.00")
        if paid and amount > 0:
            # same simulated-gateway convention as FR-8; UNIQUE(gateway_ref) = one refund max
            await s.execute(text("""
                INSERT INTO payments (booking_id, kind, amount, status, gateway_ref)
                VALUES (:b, 'REFUND', :a, 'SUCCEEDED', :ref)
                ON CONFLICT (gateway_ref) DO NOTHING"""),
                {"b": b.id, "a": amount, "ref": f"refund-booking-{b.id}"})
            refund_total += amount
            refunded += 1
        await s.execute(text("""INSERT INTO outbox_events (aggregate_id, type, payload)
                                VALUES (:b, 'booking.cancelled', CAST(:p AS jsonb))"""),
                        {"b": b.id, "p": json.dumps({
                            "booking_id": b.id, "user_id": b.user_id, "reason": "trip_cancelled",
                            "trip_id": trip_id, "refund_percent": 100 if paid else 0,
                            "refund_amount": str(amount)})})

    await s.execute(text("""INSERT INTO outbox_events (aggregate_id, type, payload)
                            VALUES (:t, 'trip.cancelled', CAST(:p AS jsonb))"""),
                    {"t": trip_id, "p": json.dumps({"trip_id": trip_id, "bookings": ids})})
    await s.commit()
    return {"trip_id": trip_id, "status": TRIP_CANCELLED, "cancelled_bookings": len(ids),
            "refunded_bookings": refunded, "refund_total": refund_total}
