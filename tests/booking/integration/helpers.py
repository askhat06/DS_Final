from __future__ import annotations

import pytest_asyncio
from sqlalchemy import text

from app.core.db import SessionLocal


class World:
    """Route A(0) -> B(1) -> C(2); leg prices 5000 (A-B) and 3000 (B-C); one bus, 10 seats."""

    def __init__(self):
        self.users: list[int] = []
        self.stations: dict[str, int] = {}
        self.route_id = self.bus_id = self.trip_id = 0
        self.seats: list[int] = []

    @property
    def A(self): return self.stations["A"]
    @property
    def B(self): return self.stations["B"]
    @property
    def C(self): return self.stations["C"]

    async def add_trip(self, hours_ahead: float = 72, status: str = "SCHEDULED") -> int:
        async with SessionLocal() as s, s.begin():
            return (await s.execute(text(
                "INSERT INTO trips (route_id, bus_id, departure_at, status) VALUES "
                "(:r, :b, now() + make_interval(secs => :sec), :st) RETURNING id"),
                {"r": self.route_id, "b": self.bus_id, "sec": hours_ahead * 3600,
                 "st": status})).scalar_one()

    async def insert_booking(self, user_id, trip_id, seat_id, frm, to, status="CONFIRMED",
                             total=8000, held_for_s: float | None = None) -> int:
        async with SessionLocal() as s, s.begin():
            bid = (await s.execute(text(
                "INSERT INTO bookings (user_id, status, hold_expires_at, total_amount) VALUES "
                "(:u, :st, CASE WHEN CAST(:h AS double precision) IS NULL THEN NULL "
                "ELSE now() + make_interval(secs => CAST(:h AS double precision)) END, :t) "
                "RETURNING id"),
                {"u": user_id, "st": status, "h": held_for_s, "t": total})).scalar_one()
            await s.execute(text(
                "INSERT INTO tickets (booking_id, trip_id, seat_id, from_idx, to_idx, "
                "passenger_name, price, status) VALUES (:b, :t, :s, :f, :to, 'X', :p, :st)"),
                {"b": bid, "t": trip_id, "s": seat_id, "f": frm, "to": to, "p": total,
                 "st": status})
            return bid


@pytest_asyncio.fixture
async def world() -> World:
    w = World()
    async with SessionLocal() as s, s.begin():
        for i, role in enumerate(["USER", "USER", "ADMIN"], start=1):
            w.users.append((await s.execute(text(
                "INSERT INTO users (email, password_hash, role) VALUES (:e, 'x', :r) "
                "RETURNING id"), {"e": f"u{i}@t.kz", "r": role})).scalar_one())
        for n in "ABC":
            w.stations[n] = (await s.execute(text(
                "INSERT INTO stations (name, city) VALUES (:n, :n) RETURNING id"),
                {"n": n})).scalar_one()
        w.route_id = (await s.execute(text(
            "INSERT INTO routes (code, name) VALUES ('R1', 'A-B-C') RETURNING id"))).scalar_one()
        for i, (n, price) in enumerate([("A", 0), ("B", 5000), ("C", 3000)]):
            await s.execute(text(
                "INSERT INTO route_stops (route_id, stop_idx, station_id, segment_price, "
                "minutes_from_start) VALUES (:r, :i, :s, :p, :m)"),
                {"r": w.route_id, "i": i, "s": w.stations[n], "p": price, "m": i * 120})
        w.bus_id = (await s.execute(text(
            "INSERT INTO buses (plate_number, seat_count) VALUES ('B1', 10) "
            "RETURNING id"))).scalar_one()
        for n in range(1, 11):
            w.seats.append((await s.execute(text(
                "INSERT INTO seats (bus_id, seat_number) VALUES (:b, :n) RETURNING id"),
                {"b": w.bus_id, "n": n})).scalar_one())
    w.trip_id = await w.add_trip()
    return w


def hold_body(w: World, seat_ids, frm="A", to="C", trip_id=None) -> dict:
    return {"trip_id": trip_id or w.trip_id, "from_station_id": w.stations[frm],
            "to_station_id": w.stations[to],
            "seats": [{"seat_id": s, "passenger_name": f"P{s}"} for s in seat_ids]}
