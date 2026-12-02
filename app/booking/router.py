from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.booking import availability
from app.booking import service as svc
from app.booking.schemas import (
    BookingListOut,
    BookingOut,
    BookingStatus,
    CancelOut,
    HoldRequest,
    SeatMapOut,
)
from app.core import idempotency
from app.core.db import get_session
from app.core.deps import CurrentUser, get_current_user, require_role

router = APIRouter(tags=["booking"])
IdemKey = Header(None, alias="Idempotency-Key", max_length=200)


@router.get("/trips/{trip_id}/seats", response_model=SeatMapOut)
async def get_seats(
    trip_id: int,
    from_station: int = Query(alias="from", gt=0, description="origin station id"),
    to_station: int = Query(alias="to", gt=0, description="destination station id"),
    session: AsyncSession = Depends(get_session),
):
    """FR-5: seat availability for one segment of a trip (public)."""
    async with session.begin():
        return await availability.seat_map(
            session, trip_id, from_station, to_station, dt.datetime.now(dt.UTC)
        )


@router.post(
    "/bookings",
    status_code=201,
    response_model=BookingOut,
    responses={
        409: {"description": "Seat taken / key in progress"},
        422: {"description": "Idempotency-Key reused with other body"},
    },
)
async def create_booking(
    payload: HoldRequest,
    request: Request,
    user: CurrentUser = Depends(require_role("USER")),
    idempotency_key: str | None = IdemKey,
):
    """FR-6: hold seats on a segment for 10 minutes."""

    async def work(s):
        booking = await svc.create_hold(s, user.id, payload)
        return 201, BookingOut.model_validate(booking).model_dump(mode="json")

    code, body = await idempotency.execute(
        user_id=user.id,
        key=idempotency_key,
        method="POST",
        path=request.url.path,
        body=payload.model_dump(mode="json"),
        work=work,
    )
    return JSONResponse(status_code=code, content=body)


@router.post("/bookings/{booking_id}/cancel", response_model=CancelOut)
async def cancel_booking(
    booking_id: int,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    idempotency_key: str | None = IdemKey,
):
    """FR-8: cancel with refund rules (>24h 100%, 2-24h 50%, <2h 0%, none after departure)."""

    async def work(s):
        result = await svc.cancel_booking(s, user.id, booking_id)
        return 200, CancelOut.model_validate(result).model_dump(mode="json")

    code, body = await idempotency.execute(
        user_id=user.id,
        key=idempotency_key,
        method="POST",
        path=request.url.path,
        body={},
        work=work,
    )
    return JSONResponse(status_code=code, content=body)


@router.get("/me/bookings", response_model=BookingListOut)
async def my_bookings(
    status: BookingStatus | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """FR-9: my bookings, optional status filter, paginated."""
    async with session.begin():
        return await svc.list_bookings(session, user.id, status, page, page_size)
