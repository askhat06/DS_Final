"""Transactional outbox relay (FR-10 notifications).

Business transactions (payment, cancel, trip cancel, hold expiry) insert an `outbox_events`
row in the SAME transaction as their state change, so an event exists if and only if the
change committed. This relay, running in every replica, turns events into notifications:

    claim   SELECT ... WHERE sent_at IS NULL AND next_attempt_at <= now()
            ORDER BY id LIMIT n FOR UPDATE SKIP LOCKED
    deliver one SAVEPOINT per event: write the in-app notification and log it
    ack     sent_at = now()              (same transaction as the claim)
    fail    attempts + 1, last_error, next_attempt_at = now() + backoff  (never dropped)

SKIP LOCKED lets three replicas drain the queue in parallel without taking the same event.
Delivery is at-least-once: if a relay dies after delivering but before committing, the event
is delivered again. The consumer is idempotent (UNIQUE(event_id, user_id) + ON CONFLICT DO
NOTHING), so a duplicate delivery still yields exactly one notification. The in-app inbox is
the delivery channel; an e-mail/SMS sender would plug in next to `_deliver` with the event id
as its idempotency key.
"""
from __future__ import annotations

import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import SessionLocal
from app.notifications.messages import SILENT_EVENTS, render

log = logging.getLogger(__name__)
MAX_BACKOFF_SECONDS = 300


def backoff_seconds(attempts: int) -> int:
    """2, 4, 8, ... seconds, capped at 5 minutes."""
    return min(MAX_BACKOFF_SECONDS, 2 ** max(1, attempts))


async def _recipient(s: AsyncSession, payload: dict) -> int | None:
    if payload.get("user_id") is not None:
        return int(payload["user_id"])
    if payload.get("booking_id") is None:
        return None
    return (await s.execute(text("SELECT user_id FROM bookings WHERE id = :b"),
                            {"b": payload["booking_id"]})).scalar_one_or_none()


async def _deliver(s: AsyncSession, event) -> None:
    if event.type in SILENT_EVENTS:
        return
    msg = render(event.type, event.payload)
    if msg is None:
        log.warning("outbox event %s has unknown type %r; marking it sent", event.id, event.type)
        return
    user_id = await _recipient(s, event.payload)
    if user_id is None:
        raise ValueError(f"no recipient for event {event.id} ({event.type})")
    await s.execute(
        text("""INSERT INTO notifications (user_id, event_id, subject, body, created_at)
                VALUES (:u, :e, :s, :b, :t)
                ON CONFLICT (event_id, user_id) DO NOTHING"""),
        {"u": user_id, "e": event.id, "s": msg.subject, "b": msg.body, "t": event.created_at})
    log.info("notification user=%s event=%s type=%s: %s", user_id, event.id, event.type,
             msg.subject)


async def relay_once(batch_size: int = 100) -> int:
    """Process one batch. Returns how many events were acknowledged."""
    async with SessionLocal() as s, s.begin():
        events = (await s.execute(
            text("""SELECT id, type, payload, attempts, created_at FROM outbox_events
                    WHERE sent_at IS NULL AND next_attempt_at <= now()
                    ORDER BY id LIMIT :n FOR UPDATE SKIP LOCKED"""),
            {"n": batch_size})).all()
        sent = 0
        for event in events:
            try:
                async with s.begin_nested():  # a failing event must not undo the others
                    await _deliver(s, event)
            except Exception as exc:
                attempts = event.attempts + 1
                log.warning("outbox event %s failed (attempt %d): %r", event.id, attempts, exc)
                await s.execute(
                    text("""UPDATE outbox_events
                            SET attempts = :a, last_error = :err,
                                next_attempt_at = now() + make_interval(secs => :delay)
                            WHERE id = :id"""),
                    {"a": attempts, "err": repr(exc)[:500], "delay": backoff_seconds(attempts),
                     "id": event.id})
                continue
            await s.execute(text("UPDATE outbox_events SET sent_at = now() WHERE id = :id"),
                            {"id": event.id})
            sent += 1
        return sent
