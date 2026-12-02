"""FR-2/FR-3 admin catalog: stations, routes, trips. ADMIN role only."""

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import trips
from app.catalog.models import Route, RouteStop, Station, Trip
from app.catalog.schemas import (
    RouteIn,
    RouteOut,
    StationIn,
    StationOut,
    TripCancelOut,
    TripIn,
    TripOut,
)
from app.core.db import get_session
from app.core.deps import require_role
from app.core.errors import pg_sqlstate

UNIQUE_VIOLATION = "23505"
FK_VIOLATION = "23503"
CENT = Decimal("0.01")

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_role("ADMIN"))])


def _err(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code, detail={"code": code, "message": message})


async def _commit(s: AsyncSession, *, conflict: str, in_use: str) -> None:
    """Commit and turn duplicate / still-referenced rows into 409 (the global handler
    would otherwise answer 500 for any IntegrityError that is not 23P01)."""
    try:
        await s.commit()
    except IntegrityError as exc:
        await s.rollback()
        code = pg_sqlstate(exc)
        if code == UNIQUE_VIOLATION:
            raise _err(409, conflict, "Already exists") from exc
        if code == FK_VIOLATION:
            raise _err(409, in_use, "Still referenced by other records") from exc
        raise


# ---- stations -------------------------------------------------------------


@router.get("/stations", response_model=list[StationOut])
async def list_stations(s: AsyncSession = Depends(get_session)):
    return (await s.scalars(select(Station).order_by(Station.id))).all()


@router.post("/stations", response_model=StationOut, status_code=status.HTTP_201_CREATED)
async def create_station(body: StationIn, s: AsyncSession = Depends(get_session)):
    station = Station(name=body.name, city=body.city)
    s.add(station)
    await _commit(s, conflict="station_exists", in_use="station_in_use")
    return station


@router.put("/stations/{station_id}", response_model=StationOut)
async def update_station(station_id: int, body: StationIn,
                         s: AsyncSession = Depends(get_session)):
    station = await s.get(Station, station_id)
    if station is None:
        raise _err(404, "station_not_found", "Station not found")
    station.name, station.city = body.name, body.city
    await _commit(s, conflict="station_exists", in_use="station_in_use")
    return station


@router.delete("/stations/{station_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_station(station_id: int, s: AsyncSession = Depends(get_session)):
    station = await s.get(Station, station_id)
    if station is None:
        raise _err(404, "station_not_found", "Station not found")
    await s.delete(station)
    await _commit(s, conflict="station_exists", in_use="station_in_use")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---- routes ---------------------------------------------------------------


@router.get("/routes", response_model=list[RouteOut])
async def list_routes(s: AsyncSession = Depends(get_session)):
    return (await s.scalars(select(Route).order_by(Route.id))).all()


@router.get("/routes/{route_id}", response_model=RouteOut)
async def get_route(route_id: int, s: AsyncSession = Depends(get_session)):
    route = await s.get(Route, route_id)
    if route is None:
        raise _err(404, "route_not_found", "Route not found")
    return route


@router.post("/routes", response_model=RouteOut, status_code=status.HTTP_201_CREATED)
async def create_route(body: RouteIn, s: AsyncSession = Depends(get_session)):
    ids = [stop.station_id for stop in body.stops]
    found = set((await s.scalars(select(Station.id).where(Station.id.in_(ids)))).all())
    missing = sorted(set(ids) - found)
    if missing:
        raise _err(404, "station_not_found", f"Unknown station ids: {missing}")

    route = Route(code=body.code, name=body.name, stops=[
        RouteStop(stop_idx=i, station_id=stop.station_id,
                  segment_price=stop.segment_price.quantize(CENT),
                  minutes_from_start=stop.minutes_from_start)
        for i, stop in enumerate(body.stops)
    ])
    s.add(route)
    await _commit(s, conflict="route_exists", in_use="route_in_use")
    return route


@router.delete("/routes/{route_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_route(route_id: int, s: AsyncSession = Depends(get_session)):
    route = await s.get(Route, route_id)
    if route is None:
        raise _err(404, "route_not_found", "Route not found")
    await s.delete(route)  # stops cascade; trips on this route -> 409 route_in_use
    await _commit(s, conflict="route_exists", in_use="route_in_use")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---- trips (FR-3) -----------------------------------------------------------


@router.post("/trips", response_model=TripOut, status_code=status.HTTP_201_CREATED)
async def create_trip(body: TripIn, s: AsyncSession = Depends(get_session)):
    return await trips.create_trip(s, body.route_id, body.bus_id, body.departure_at)


@router.get("/trips/{trip_id}", response_model=TripOut)
async def get_trip(trip_id: int, s: AsyncSession = Depends(get_session)):
    trip = await s.get(Trip, trip_id)
    if trip is None:
        raise _err(404, "trip_not_found", "Trip not found")
    return trip


@router.post("/trips/{trip_id}/cancel", response_model=TripCancelOut)
async def cancel_trip(trip_id: int, s: AsyncSession = Depends(get_session)):
    return await trips.cancel_trip(s, trip_id)
