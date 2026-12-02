"""FR-6 (hold), FR-8 (cancel), FR-9 (list). All functions expect a session whose
transaction is already open (see app.idempotency.execute) and never commit themselves.

Lock order (important for deadlock-freedom, share with owners A and C):
    trip row (FOR SHARE)  ->  seat rows (FOR UPDATE, ascending id)
                          ->  expired-hold booking rows (FOR UPDATE SKIP LOCKED)
Cancellation / payment lock only the booking row, so no cycle exists.
"""
from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.booking import availability, domain
from app.booking.schemas import HoldRequest
from app.core.config import get_settings


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message, **extra})


async def _expire_stale_holds(s: AsyncSession, trip_id: int, seat_ids: list[int]) -> None:
    """Free seats whose hold already lapsed but the background worker has not swept yet.
    SKIP LOCKED: a booking being paid right now is left alone (the seat then stays taken)."""
    ids = [r.id for r in (await s.execute(
        text("""SELECT b.id FROM bookings b
                WHERE b.status = 'HELD' AND b.hold_expires_at < now()
                  AND b.id IN (SELECT booking_id FROM tickets
                               WHERE trip_id = :trip AND seat_id = ANY(:seats))
                ORDER BY b.id FOR UPDATE OF b SKIP LOCKED"""),
        {"trip": trip_id, "seats": seat_ids})).all()]
    if ids:
        await s.execute(text("UPDATE tickets SET status = 'EXPIRED' "
                             "WHERE booking_id = ANY(:ids) AND status = 'HELD'"), {"ids": ids})
        await s.execute(text("UPDATE bookings SET status = 'EXPIRED' WHERE id = ANY(:ids)"),
                        {"ids": ids})


async def _ticket_dicts(s: AsyncSession, booking_id: int) -> list[dict]:
    rows = (await s.execute(
        text("""SELECT t.id, t.trip_id, t.seat_id, se.seat_number, t.from_idx, t.to_idx,
                       t.passenger_name, t.price, t.status
                FROM tickets t JOIN seats se ON se.id = t.seat_id
                WHERE t.booking_id = :b ORDER BY t.id"""), {"b": booking_id})).mappings().all()
    return [dict(r) for r in rows]


async def create_hold(s: AsyncSession, user_id: int, req: HoldRequest) -> dict:
    now = _utcnow()
    trip = await availability.get_trip_or_404(s, req.trip_id, lock_shared=True)
    availability.ensure_bookable(trip, now)

    seat_ids = sorted(x.seat_id for x in req.seats)
    locked = (await s.execute(
        text("SELECT id, bus_id, seat_number FROM seats WHERE id = ANY(:ids) "
             "ORDER BY id FOR UPDATE"), {"ids": seat_ids})).all()
    if len(locked) != len(seat_ids) or any(r.bus_id != trip.bus_id for r in locked):
        raise _err(400, "invalid_seats", "Some seats do not exist on this trip's bus")

    seg = await availability.resolve_segment(
        s, trip.route_id, req.from_station_id, req.to_station_id)

    await _expire_stale_holds(s, trip.id, seat_ids)

    taken = [r.seat_id for r in (await s.execute(
        text("""SELECT seat_id FROM tickets
                WHERE trip_id = :trip AND seat_id = ANY(:seats)
                  AND status IN ('HELD', 'CONFIRMED')
                  AND from_idx < :to AND to_idx > :frm ORDER BY seat_id"""),
        {"trip": trip.id, "seats": seat_ids, "frm": seg.from_idx, "to": seg.to_idx}))]
    if taken:
        raise _err(409, "seat_unavailable", "Seat already taken for an overlapping segment",
                   seat_ids=taken)

    total = (seg.price * len(req.seats)).quantize(domain.CENT)
    booking = (await s.execute(
        text("""INSERT INTO bookings (user_id, status, hold_expires_at, total_amount)
                VALUES (:u, 'HELD', now() + make_interval(mins => :ttl), :total)
                RETURNING id, status, hold_expires_at, total_amount, created_at"""),
        {"u": user_id, "ttl": get_settings().hold_ttl_minutes, "total": total})).mappings().one()
    for item in sorted(req.seats, key=lambda x: x.seat_id):
        await s.execute(
            text("""INSERT INTO tickets (booking_id, trip_id, seat_id, from_idx, to_idx,
                                         passenger_name, price, status)
                    VALUES (:b, :trip, :seat, :frm, :to, :name, :price, 'HELD')"""),
            {"b": booking["id"], "trip": trip.id, "seat": item.seat_id, "frm": seg.from_idx,
             "to": seg.to_idx, "name": item.passenger_name, "price": seg.price})
    return {**booking, "tickets": await _ticket_dicts(s, booking["id"])}


async def cancel_booking(s: AsyncSession, user_id: int, booking_id: int) -> dict:
    # Row lock serialises a concurrent payment (FR-7) and cancellation on this booking.
    b = (await s.execute(
        text("SELECT id, user_id, status, total_amount FROM bookings WHERE id = :b FOR UPDATE"),
        {"b": booking_id})).one_or_none()
    if b is None or b.user_id != user_id:  # 404 for foreign bookings: do not leak existence
        raise _err(404, "booking_not_found", "Booking not found")
    if b.status in (domain.CANCELLED, domain.EXPIRED):
        raise _err(409, "booking_not_cancellable", f"Booking is already {b.status}")

    trip = (await s.execute(
        text("""SELECT tr.id, tr.departure_at, tr.status FROM trips tr
                WHERE tr.id = (SELECT trip_id FROM tickets WHERE booking_id = :b LIMIT 1)"""),
        {"b": booking_id})).one()
    if trip.status == domain.TRIP_CANCELLED:
        raise _err(409, "trip_cancelled", "Trip was cancelled; refund is handled by the trip flow")

    pct = domain.refund_percent(trip.departure_at, _utcnow())
    if pct is None:
        raise _err(409, "trip_departed", "Cannot cancel after departure")

    paid = b.status == domain.CONFIRMED
    pct = pct if paid else 0  # a HELD booking has not been charged: nothing to refund
    amount = domain.refund_amount(Decimal(b.total_amount), pct)

    await s.execute(text("UPDATE tickets SET status = 'CANCELLED' "
                         "WHERE booking_id = :b AND status IN ('HELD', 'CONFIRMED')"),
                    {"b": booking_id})
    await s.execute(text("UPDATE bookings SET status = 'CANCELLED', hold_expires_at = NULL "
                         "WHERE id = :b"), {"b": booking_id})
    if amount > 0:
        # Simulated gateway: refund is recorded as settled. UNIQUE(gateway_ref) makes a
        # second refund for the same booking impossible.
        await s.execute(
            text("""INSERT INTO payments (booking_id, kind, amount, status, gateway_ref)
                    VALUES (:b, 'REFUND', :a, 'SUCCEEDED', :ref)"""),
            {"b": booking_id, "a": amount, "ref": f"refund-booking-{booking_id}"})
    if paid:
        await s.execute(
            text("""INSERT INTO outbox_events (aggregate_id, type, payload)
                    VALUES (:b, 'booking.cancelled', CAST(:p AS jsonb))"""),
            {"b": booking_id, "p": json.dumps({
                "booking_id": booking_id, "user_id": user_id,
                "refund_percent": pct, "refund_amount": str(amount)})})
    return {"booking_id": booking_id, "status": domain.CANCELLED,
            "refund_percent": pct, "refund_amount": amount}


async def list_bookings(s: AsyncSession, user_id: int, status: str | None,
                        page: int, page_size: int) -> dict:
    where = "user_id = :u" + (" AND status = :st" if status else "")
    params: dict = {"u": user_id, **({"st": status} if status else {})}
    total = (await s.execute(text(f"SELECT count(*) FROM bookings WHERE {where}"),
                             params)).scalar_one()
    rows = (await s.execute(
        text(f"""SELECT id, status, hold_expires_at, total_amount, created_at FROM bookings
                 WHERE {where} ORDER BY created_at DESC, id DESC LIMIT :lim OFFSET :off"""),
        {**params, "lim": page_size, "off": (page - 1) * page_size})).mappings().all()
    items = [{**r, "tickets": await _ticket_dicts(s, r["id"])} for r in rows]
    return {"items": items, "total": total, "page": page, "page_size": page_size}
