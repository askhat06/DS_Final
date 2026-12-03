"""Turn outbox events into user-facing messages. Pure functions: no I/O, easy to unit-test.

Events come from several modules (payments, booking cancel, trip cancel, hold expiry);
the payload always carries `booking_id` and normally `user_id`.
`trip.cancelled` produces no message on purpose: every affected booking already got its own
`booking.cancelled` event (reason `trip_cancelled`) with the refund amount.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

SILENT_EVENTS = frozenset({"trip.cancelled"})


@dataclass(frozen=True)
class Message:
    subject: str
    body: str


def _money(value: Any) -> str:
    return f"{value} KZT"


def render(event_type: str, payload: dict[str, Any]) -> Message | None:
    """Message for the booking's owner, or None if the event needs no notification."""
    b = payload.get("booking_id")
    if event_type == "booking.confirmed":
        return Message(f"Booking #{b} confirmed",
                       f"Payment of {_money(payload.get('amount'))} received. "
                       f"Your tickets for booking #{b} are confirmed.")
    if event_type == "booking.cancelled":
        amount, pct = payload.get("refund_amount", "0"), payload.get("refund_percent", 0)
        refund = (f"A refund of {_money(amount)} ({pct}%) is on its way."
                  if pct else "No refund applies.")
        if payload.get("reason") == "trip_cancelled":
            return Message(f"Trip cancelled: booking #{b}",
                           f"The operator cancelled trip #{payload.get('trip_id')}. "
                           f"Booking #{b} is cancelled. {refund}")
        return Message(f"Booking #{b} cancelled", f"Booking #{b} is cancelled. {refund}")
    if event_type == "booking.expired":
        return Message(f"Hold expired: booking #{b}",
                       f"Booking #{b} was not paid in time; the seats were released.")
    if event_type == "payment.failed":
        return Message(f"Payment declined: booking #{b}",
                       f"Payment of {_money(payload.get('amount'))} was declined "
                       f"({payload.get('reason')}). Your seats stay held until the hold expires.")
    if event_type == "payment.refunded":
        return Message(f"Payment refunded: booking #{b}",
                       f"Booking #{b} expired or was cancelled while the payment was "
                       f"processing, so it could not be confirmed. "
                       f"Your payment of {_money(payload.get('amount'))} was refunded.")
    return None
