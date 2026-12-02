"""Pure business rules (no I/O) so they are trivially unit-testable."""
from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from decimal import ROUND_HALF_UP, Decimal

HELD = "HELD"
CONFIRMED = "CONFIRMED"
CANCELLED = "CANCELLED"
EXPIRED = "EXPIRED"
ACTIVE_TICKET_STATUSES = (HELD, CONFIRMED)
BOOKING_STATUSES = (HELD, CONFIRMED, CANCELLED, EXPIRED)

TRIP_SCHEDULED = "SCHEDULED"
TRIP_CANCELLED = "CANCELLED"

CENT = Decimal("0.01")


def segments_overlap(a_from: int, a_to: int, b_from: int, b_to: int) -> bool:
    """Half-open stop ranges [from, to) overlap iff a_from < b_to and a_to > b_from."""
    return a_from < b_to and a_to > b_from


def compute_price(segment_prices: Iterable[Decimal]) -> Decimal:
    """Price of a ticket = sum of the prices of every leg it covers."""
    return sum((Decimal(p) for p in segment_prices), Decimal("0")).quantize(CENT)


def refund_percent(departure_at: dt.datetime, now: dt.datetime) -> int | None:
    """FR-8. >24h before departure: 100, 2h..24h: 50, <2h: 0, after departure: None."""
    delta = departure_at - now
    if delta <= dt.timedelta(0):
        return None
    if delta > dt.timedelta(hours=24):
        return 100
    if delta >= dt.timedelta(hours=2):
        return 50
    return 0


def refund_amount(total: Decimal, percent: int) -> Decimal:
    return (Decimal(total) * percent / 100).quantize(CENT, rounding=ROUND_HALF_UP)
