"""FR-5: segment resolution, pricing and free-seat computation."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.booking import domain


@dataclass(frozen=True)
class Segment:
    from_idx: int
    to_idx: int
    price: Decimal


async def resolve_segment(
    s: AsyncSession, route_id: int, from_station_id: int, to_station_id: int
) -> Segment:
    """Map origin/destination stations onto stop indexes of the route and price the leg."""
    rows = (await s.execute(
        text("SELECT stop_idx, station_id, segment_price FROM route_stops "
             "WHERE route_id = :r ORDER BY stop_idx"), {"r": route_id})).all()
    idx = {r.station_id: r.stop_idx for r in rows}
    if from_station_id not in idx or to_station_id not in idx:
        raise HTTPException(400, detail={"code": "station_not_on_route",
                                         "message": "Station is not a stop of this trip's route"})
    f, t = idx[from_station_id], idx[to_station_id]
    if f >= t:
        raise HTTPException(400, detail={"code": "bad_direction",
                                         "message": "Destination must come after origin"})
    price = domain.compute_price(r.segment_price for r in rows if f < r.stop_idx <= t)
    return Segment(f, t, price)


async def get_trip_or_404(s: AsyncSession, trip_id: int, *, lock_shared: bool = False):
    sql = "SELECT id, route_id, bus_id, departure_at, status FROM trips WHERE id = :t"
    if lock_shared:
        sql += " FOR SHARE"
    trip = (await s.execute(text(sql), {"t": trip_id})).one_or_none()
    if trip is None:
        raise HTTPException(404, detail={"code": "trip_not_found", "message": "Trip not found"})
    return trip


def ensure_bookable(trip, now: dt.datetime) -> None:
    if trip.status != domain.TRIP_SCHEDULED:
        raise HTTPException(409, detail={"code": "trip_not_bookable",
                                         "message": f"Trip is {trip.status}"})
    if trip.departure_at <= now:
        raise HTTPException(409, detail={"code": "trip_departed",
                                         "message": "Trip has already departed"})


async def seat_map(s: AsyncSession, trip_id: int, from_station_id: int,
                   to_station_id: int, now: dt.datetime) -> dict:
    trip = await get_trip_or_404(s, trip_id)
    ensure_bookable(trip, now)
    seg = await resolve_segment(s, trip.route_id, from_station_id, to_station_id)
    rows = (await s.execute(
        text("""
        SELECT se.id AS seat_id, se.seat_number,
               NOT EXISTS (
                 SELECT 1 FROM tickets t JOIN bookings b ON b.id = t.booking_id
                 WHERE t.trip_id = :trip AND t.seat_id = se.id
                   AND t.from_idx < :to AND t.to_idx > :frm
                   AND (t.status = 'CONFIRMED'
                        OR (t.status = 'HELD' AND b.hold_expires_at > now()))
               ) AS available
        FROM seats se WHERE se.bus_id = :bus ORDER BY se.seat_number"""),
        {"trip": trip_id, "bus": trip.bus_id, "frm": seg.from_idx, "to": seg.to_idx},
    )).all()
    seats = [dict(seat_id=r.seat_id, seat_number=r.seat_number, available=r.available)
             for r in rows]
    return dict(
        trip_id=trip_id, from_station_id=from_station_id, to_station_id=to_station_id,
        from_idx=seg.from_idx, to_idx=seg.to_idx, price=seg.price,
        free_count=sum(1 for x in seats if x["available"]), seats=seats,
    )
