import datetime as dt
from decimal import Decimal
from itertools import pairwise

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator


class StationIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    city: str = Field(min_length=1, max_length=100)


class StationOut(StationIn):
    model_config = ConfigDict(from_attributes=True)
    id: int


class RouteStopIn(BaseModel):
    station_id: int = Field(gt=0)
    segment_price: Decimal = Field(ge=0, max_digits=10, decimal_places=2)
    minutes_from_start: int = Field(ge=0)


class RouteStopOut(RouteStopIn):
    model_config = ConfigDict(from_attributes=True)
    stop_idx: int


class RouteIn(BaseModel):
    code: str = Field(min_length=1, max_length=20)
    name: str = Field(min_length=1, max_length=200)
    stops: list[RouteStopIn] = Field(min_length=2, max_length=50)

    @field_validator("stops")
    @classmethod
    def check_stops(cls, stops: list[RouteStopIn]) -> list[RouteStopIn]:
        if stops[0].segment_price != 0 or stops[0].minutes_from_start != 0:
            raise ValueError("first stop must have segment_price 0 and minutes_from_start 0")
        if len({s.station_id for s in stops}) != len(stops):
            raise ValueError("a station may appear only once on a route")
        minutes = [s.minutes_from_start for s in stops]
        if any(a >= b for a, b in pairwise(minutes)):
            raise ValueError("minutes_from_start must strictly increase")
        return stops


class RouteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    code: str
    name: str
    stops: list[RouteStopOut]


class TripIn(BaseModel):
    route_id: int = Field(gt=0)
    bus_id: int = Field(gt=0)
    departure_at: AwareDatetime


class TripOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    route_id: int
    bus_id: int
    departure_at: dt.datetime
    status: str


class TripAdminItem(TripOut):
    route_code: str
    bus_plate: str
    active_bookings: int


class BusOut(BaseModel):
    id: int
    plate_number: str
    seat_count: int


class TripCancelOut(BaseModel):
    trip_id: int
    status: str
    cancelled_bookings: int
    refunded_bookings: int
    refund_total: Decimal


class TripSearchItem(BaseModel):
    trip_id: int
    route_code: str
    route_name: str
    from_station_id: int  # pass as ?from= to GET /trips/{id}/seats
    from_station: str
    to_station_id: int  # pass as ?to=
    to_station: str
    departure_at: dt.datetime
    arrival_at: dt.datetime
    price: Decimal
    available_seats: int


class TripStopTime(BaseModel):
    stop_idx: int  # tickets refer to stops by this index (from_idx / to_idx)
    station_id: int
    station: str
    city: str
    at: dt.datetime  # departure from (or arrival at) this stop


class TripDetailOut(BaseModel):
    id: int
    status: str
    departure_at: dt.datetime
    route_code: str
    route_name: str
    stops: list[TripStopTime]


class TripSearchOut(BaseModel):
    items: list[TripSearchItem]
    total: int
    page: int
    page_size: int
