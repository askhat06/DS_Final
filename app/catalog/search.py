"""FR-4 public trip search: GET /trips?from=<city>&to=<city>&date=YYYY-MM-DD&page=N."""

import datetime as dt

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import cache
from app.catalog.schemas import TripSearchItem, TripSearchOut
from app.core.config import get_settings
from app.core.db import get_session

router = APIRouter(tags=["search"])

# One row per (trip, origin stop in city `from`, later stop in city `to`).
# Times: departure from the origin stop = trip start + minutes_from_start of that stop;
# `date` is the local calendar day (Asia/Almaty) of that departure.
# Price: sum of the legs arriving at stops from_idx+1 .. to_idx.
# Free seats: same rule as FR-5 (CONFIRMED, or HELD with a live hold, overlapping segment).
SEARCH_SQL = text("""
WITH day AS (
    SELECT CAST(:d AS date)::timestamp AT TIME ZONE CAST(:tz AS text) AS lo,
           (CAST(:d AS date) + 1)::timestamp AT TIME ZONE CAST(:tz AS text) AS hi
)
SELECT t.id AS trip_id, r.code AS route_code, r.name AS route_name,
       fs.station_id AS from_station_id, fst.name AS from_station,
       ts.station_id AS to_station_id, tst.name AS to_station,
       t.departure_at + make_interval(mins => fs.minutes_from_start) AS departure_at,
       t.departure_at + make_interval(mins => ts.minutes_from_start) AS arrival_at,
       (SELECT COALESCE(SUM(rs.segment_price), 0) FROM route_stops rs
         WHERE rs.route_id = t.route_id
           AND rs.stop_idx > fs.stop_idx AND rs.stop_idx <= ts.stop_idx) AS price,
       b.seat_count - (
           SELECT COUNT(DISTINCT tk.seat_id) FROM tickets tk
           JOIN bookings bk ON bk.id = tk.booking_id
           WHERE tk.trip_id = t.id
             AND tk.from_idx < ts.stop_idx AND tk.to_idx > fs.stop_idx
             AND (tk.status = 'CONFIRMED'
                  OR (tk.status = 'HELD' AND bk.hold_expires_at > now()))
       ) AS available_seats,
       COUNT(*) OVER () AS total
FROM day, trips t
JOIN routes r       ON r.id = t.route_id
JOIN buses b        ON b.id = t.bus_id
JOIN route_stops fs ON fs.route_id = t.route_id
JOIN stations fst   ON fst.id = fs.station_id
JOIN route_stops ts ON ts.route_id = t.route_id AND ts.stop_idx > fs.stop_idx
JOIN stations tst   ON tst.id = ts.station_id
WHERE t.status = 'SCHEDULED'
  AND lower(fst.city) = lower(:from_city)
  AND lower(tst.city) = lower(:to_city)
  AND t.departure_at < day.hi
  AND t.departure_at + make_interval(mins => fs.minutes_from_start) >= GREATEST(day.lo, now())
  AND t.departure_at + make_interval(mins => fs.minutes_from_start) < day.hi
ORDER BY departure_at, trip_id, from_station_id, to_station_id
LIMIT :limit OFFSET :offset
""")


async def search_trips(s: AsyncSession, from_city: str, to_city: str, day: dt.date,
                       page: int) -> TripSearchOut:
    settings = get_settings()
    size = settings.search_page_size
    rows = (await s.execute(SEARCH_SQL, {
        "d": day, "tz": settings.search_timezone, "from_city": from_city.strip(),
        "to_city": to_city.strip(), "limit": size, "offset": (page - 1) * size,
    })).mappings().all()
    total = rows[0]["total"] if rows else 0
    items = [TripSearchItem(**{k: v for k, v in r.items() if k != "total"}) for r in rows]
    return TripSearchOut(items=items, total=total, page=page, page_size=size)


@router.get("/cities", response_model=list[str])
async def list_cities(s: AsyncSession = Depends(get_session)):
    """Cities that have at least one station, for the search form."""
    rows = await s.execute(text("SELECT DISTINCT city FROM stations ORDER BY city"))
    return rows.scalars().all()


@router.get("/trips", response_model=TripSearchOut)
async def get_trips(
    response: Response,
    from_city: str = Query(alias="from", min_length=1, max_length=100),
    to_city: str = Query(alias="to", min_length=1, max_length=100),
    day: dt.date = Query(alias="date"),
    page: int = Query(1, ge=1, le=1000),
    s: AsyncSession = Depends(get_session),
):
    """Cache-aside: Redis hit -> return; miss or Redis error -> PostgreSQL, then fill."""
    key = f"search:v1:{from_city.strip().lower()}:{to_city.strip().lower()}:{day}:{page}"
    cached = await cache.get_json(key)
    if cached is not None:
        response.headers["X-Cache"] = "HIT"
        return cached

    result = await search_trips(s, from_city, to_city, day, page)
    await cache.set_json(key, result.model_dump(mode="json"),
                         get_settings().search_cache_ttl_seconds)
    response.headers["X-Cache"] = "MISS"
    return result
