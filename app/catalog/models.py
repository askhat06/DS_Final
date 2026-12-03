"""ORM view of the catalog tables. The schema itself is owned by Alembic (migration 0001)."""

import datetime as dt
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base

TRIP_SCHEDULED = "SCHEDULED"
TRIP_CANCELLED = "CANCELLED"
TRIP_COMPLETED = "COMPLETED"


class Station(Base):
    __tablename__ = "stations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    city: Mapped[str] = mapped_column(String(100))


class Route(Base):
    __tablename__ = "routes"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    code: Mapped[str] = mapped_column(String(20), unique=True)
    name: Mapped[str] = mapped_column(String(200))

    stops: Mapped[list["RouteStop"]] = relationship(
        order_by="RouteStop.stop_idx", cascade="all, delete-orphan", lazy="selectin"
    )


class RouteStop(Base):
    __tablename__ = "route_stops"
    __table_args__ = (UniqueConstraint("route_id", "station_id"),)

    route_id: Mapped[int] = mapped_column(ForeignKey("routes.id"), primary_key=True)
    stop_idx: Mapped[int] = mapped_column(primary_key=True)
    station_id: Mapped[int] = mapped_column(ForeignKey("stations.id"))
    # price of the leg ARRIVING at this stop (stop 0 = 0); ticket i->j = sum over i < idx <= j
    segment_price: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    minutes_from_start: Mapped[int]


class Trip(Base):
    __tablename__ = "trips"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    route_id: Mapped[int] = mapped_column(ForeignKey("routes.id"))
    # buses/seats belong to the booking module (raw SQL there), so no ORM FK here
    bus_id: Mapped[int] = mapped_column(BigInteger)
    departure_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(default=TRIP_SCHEDULED)
