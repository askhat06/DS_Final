from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.config import get_settings

BookingStatus = Literal["HELD", "CONFIRMED", "CANCELLED", "EXPIRED"]


class SeatRequest(BaseModel):
    seat_id: int = Field(gt=0)
    passenger_name: str = Field(min_length=1, max_length=100)


class HoldRequest(BaseModel):
    trip_id: int = Field(gt=0)
    from_station_id: int = Field(gt=0)
    to_station_id: int = Field(gt=0)
    seats: list[SeatRequest] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> HoldRequest:
        if self.from_station_id == self.to_station_id:
            raise ValueError("from_station_id and to_station_id must differ")
        if len(self.seats) > get_settings().max_seats_per_booking:
            raise ValueError(f"at most {get_settings().max_seats_per_booking} seats per booking")
        ids = [s.seat_id for s in self.seats]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate seat_id")
        return self


class TicketOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    trip_id: int
    seat_id: int
    seat_number: int
    from_idx: int
    to_idx: int
    passenger_name: str
    price: Decimal
    status: str


class BookingOut(BaseModel):
    id: int
    status: BookingStatus
    hold_expires_at: dt.datetime | None
    total_amount: Decimal
    created_at: dt.datetime
    tickets: list[TicketOut]


class BookingListOut(BaseModel):
    items: list[BookingOut]
    total: int
    page: int
    page_size: int


class CancelOut(BaseModel):
    booking_id: int
    status: BookingStatus
    refund_percent: int
    refund_amount: Decimal


class SeatAvailability(BaseModel):
    seat_id: int
    seat_number: int
    available: bool


class SeatMapOut(BaseModel):
    trip_id: int
    from_station_id: int
    to_station_id: int
    from_idx: int
    to_idx: int
    price: Decimal
    free_count: int
    seats: list[SeatAvailability]
