"""Idempotent seed: stations, 2 routes, 3 buses (45 seats), a week of trips, admin + demo users.

Run after migrations:  python -m scripts.seed
Demo logins: admin@example.com / Admin123!   user1..3@example.com / User123!
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
from zoneinfo import ZoneInfo

import bcrypt
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

TZ = ZoneInfo("Asia/Almaty")
SEATS_PER_BUS = 45
STATIONS = [("Almaty Sairan", "Almaty"), ("Balkhash Bus Station", "Balkhash"),
            ("Karaganda Bus Station", "Karaganda"), ("Astana Saparzhay", "Astana"),
            ("Taraz Bus Station", "Taraz"), ("Shymkent Bus Station", "Shymkent")]
# (stop station name, price of the leg arriving at this stop in KZT, minutes from start)
ROUTES = {
    ("ALA-AST", "Almaty - Karaganda - Astana"): [
        ("Almaty Sairan", 0, 0), ("Balkhash Bus Station", 7000, 360),
        ("Karaganda Bus Station", 4500, 600), ("Astana Saparzhay", 3500, 780)],
    ("ALA-SHY", "Almaty - Taraz - Shymkent"): [
        ("Almaty Sairan", 0, 0), ("Taraz Bus Station", 4000, 420),
        ("Shymkent Bus Station", 1500, 540)],
}
BUSES = [("100ABC02", "ALA-AST", [8, 20]), ("200ABC02", "ALA-AST", [14]),
         ("300ABC02", "ALA-SHY", [9])]
USERS = [("admin@example.com", "Admin123!", "ADMIN"), ("user1@example.com", "User123!", "USER"),
         ("user2@example.com", "User123!", "USER"), ("user3@example.com", "User123!", "USER")]


def _hash(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt(rounds=10)).decode()


async def seed() -> None:
    engine = create_async_engine(
        os.environ.get("DATABASE_URL", "postgresql+asyncpg://bus:bus@localhost:5432/bus")
    )
    async with engine.begin() as c:
        # advisory lock: safe even if two migrate containers were started by mistake
        await c.execute(text("SELECT pg_advisory_xact_lock(424242)"))
        if (await c.execute(text("SELECT count(*) FROM stations"))).scalar_one():
            print("seed: already populated, skipping")
            return
        for email, pw, role in USERS:
            await c.execute(text("INSERT INTO users (email, password_hash, role) "
                                 "VALUES (:e, :p, :r)"), {"e": email, "p": _hash(pw), "r": role})
        st = {}
        for name, city in STATIONS:
            st[name] = (await c.execute(text(
                "INSERT INTO stations (name, city) VALUES (:n, :c) RETURNING id"),
                {"n": name, "c": city})).scalar_one()
        route_ids = {}
        for (code, name), stops in ROUTES.items():
            rid = (await c.execute(text(
                "INSERT INTO routes (code, name) VALUES (:c, :n) RETURNING id"),
                {"c": code, "n": name})).scalar_one()
            route_ids[code] = rid
            for i, (sname, price, mins) in enumerate(stops):
                await c.execute(text(
                    "INSERT INTO route_stops (route_id, stop_idx, station_id, segment_price, "
                    "minutes_from_start) VALUES (:r, :i, :s, :p, :m)"),
                    {"r": rid, "i": i, "s": st[sname], "p": price, "m": mins})
        today = dt.datetime.now(TZ).date()
        for plate, code, hours in BUSES:
            bid = (await c.execute(text(
                "INSERT INTO buses (plate_number, seat_count) VALUES (:p, :n) RETURNING id"),
                {"p": plate, "n": SEATS_PER_BUS})).scalar_one()
            await c.execute(text(
                "INSERT INTO seats (bus_id, seat_number) "
                "SELECT :b, g FROM generate_series(1, :n) g"), {"b": bid, "n": SEATS_PER_BUS})
            for day in range(1, 8):
                for hour in hours:
                    dep = dt.datetime.combine(today + dt.timedelta(days=day),
                                              dt.time(hour, 0), tzinfo=TZ)
                    await c.execute(text(
                        "INSERT INTO trips (route_id, bus_id, departure_at) VALUES (:r, :b, :d)"),
                        {"r": route_ids[code], "b": bid, "d": dep})
        print("seed: done")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed())
