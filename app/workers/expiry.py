"""Hold-expiry worker (FR-10, NFR-6): return unpaid seats to sale.

Every replica runs it (default every 15 s). One pass, one transaction:

    SELECT id, user_id FROM bookings
    WHERE status = 'HELD' AND hold_expires_at < now()
    ORDER BY hold_expires_at LIMIT n FOR UPDATE SKIP LOCKED

SKIP LOCKED means two replicas never expire the same booking (each sees only rows nobody
else has locked) and the worker never waits behind a payment or cancellation that holds the
booking row; such a booking is simply picked up on a later pass if it is still HELD.
Bookings and their tickets become EXPIRED (which takes them out of the exclusion constraint,
so the seats are bookable again) and one `booking.expired` outbox event is written per
booking, in the same transaction. The worker locks only booking rows and never waits for a
lock, so it cannot deadlock with the trip -> booking order used by requests.
"""
from __future__ import annotations

from sqlalchemy import text

from app.core.db import SessionLocal


async def expire_holds(batch_size: int = 100) -> int:
    """Expire one batch of lapsed holds. Returns how many bookings were expired."""
    async with SessionLocal() as s, s.begin():
        ids = [r.id for r in (await s.execute(
            text("""SELECT id FROM bookings
                    WHERE status = 'HELD' AND hold_expires_at < now()
                    ORDER BY hold_expires_at LIMIT :n FOR UPDATE SKIP LOCKED"""),
            {"n": batch_size})).all()]
        if not ids:
            return 0
        await s.execute(text("UPDATE tickets SET status = 'EXPIRED' "
                             "WHERE booking_id = ANY(:ids) AND status = 'HELD'"), {"ids": ids})
        await s.execute(text("UPDATE bookings SET status = 'EXPIRED' WHERE id = ANY(:ids)"),
                        {"ids": ids})
        await s.execute(
            text("""INSERT INTO outbox_events (aggregate_id, type, payload)
                    SELECT id, 'booking.expired',
                           jsonb_build_object('booking_id', id, 'user_id', user_id)
                    FROM bookings WHERE id = ANY(:ids) ORDER BY id"""), {"ids": ids})
        return len(ids)
