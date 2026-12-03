"""FR-4 trip search: segment price, free seats, local date, Redis cache-aside (PA/EL)."""
import datetime as dt
import os

import pytest
from redis import Redis
from sqlalchemy import text

from app.catalog import cache
from app.core.config import get_settings
from app.core.db import SessionLocal


async def local_date(trip_id: int, minutes: int = 0) -> str:
    async with SessionLocal() as s:
        return str((await s.execute(text(
            "SELECT ((departure_at + make_interval(mins => :m)) AT TIME ZONE 'Asia/Almaty')::date "
            "FROM trips WHERE id = :t"), {"t": trip_id, "m": minutes})).scalar_one())


async def search(client, frm, to, date, **extra):
    return await client.get("/trips", params={"from": frm, "to": to, "date": date, **extra})


@pytest.fixture(scope="module")
def redis_url():
    url = os.environ.get("TEST_REDIS_URL")
    if url:
        yield url
        return
    from testcontainers.redis import RedisContainer  # needs Docker

    with RedisContainer("redis:7-alpine") as rc:
        yield f"redis://{rc.get_container_host_ip()}:{rc.get_exposed_port(6379)}/0"


@pytest.fixture
def use_redis(monkeypatch):
    """Point the app at a Redis URL for one test and drop the cached client after it."""
    def _use(url):
        monkeypatch.setattr(get_settings(), "redis_url", url)
        cache._client = None
    yield _use
    cache._client = None


async def test_cities_for_the_search_form(client, world):
    r = await client.get("/cities")
    assert r.status_code == 200 and r.json() == ["A", "B", "C"]


async def test_full_route_search(client, world):
    date = await local_date(world.trip_id)
    r = await search(client, "a", "C ", date)  # city match is case/space-insensitive
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1 and body["page"] == 1
    item = body["items"][0]
    assert item["trip_id"] == world.trip_id
    assert (item["from_station_id"], item["to_station_id"]) == (world.A, world.C)
    assert item["price"] == "8000.00"
    assert item["available_seats"] == 10


async def test_sub_segment_price_times_and_seat_link(client, world):
    date = await local_date(world.trip_id, minutes=120)
    item = (await search(client, "B", "C", date)).json()["items"][0]
    assert item["price"] == "3000.00"
    full = (await search(client, "A", "C", await local_date(world.trip_id))).json()["items"][0]
    gap = dt.datetime.fromisoformat(item["departure_at"]) - dt.datetime.fromisoformat(
        full["departure_at"])
    assert gap == dt.timedelta(minutes=120)  # B is 120 min after A on this route
    seats = await client.get(f"/trips/{item['trip_id']}/seats",
                             params={"from": item["from_station_id"], "to": item["to_station_id"]})
    assert seats.status_code == 200 and seats.json()["price"] == "3000.00"


async def test_trip_timetable_maps_stop_indexes_to_stations_and_times(client, world):
    r = await client.get(f"/trips/{world.trip_id}")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "SCHEDULED" and body["route_code"] == "R1"
    assert [s["stop_idx"] for s in body["stops"]] == [0, 1, 2]
    assert [s["station_id"] for s in body["stops"]] == [world.A, world.B, world.C]
    times = [dt.datetime.fromisoformat(s["at"]) for s in body["stops"]]
    assert times[0] == dt.datetime.fromisoformat(body["departure_at"])
    assert times[2] - times[0] == dt.timedelta(minutes=240)
    missing = await client.get("/trips/999999")
    assert missing.status_code == 404 and missing.json()["detail"]["code"] == "trip_not_found"


async def test_wrong_direction_or_day_finds_nothing(client, world):
    date = await local_date(world.trip_id)
    assert (await search(client, "C", "A", date)).json()["items"] == []
    assert (await search(client, "A", "C", "2020-01-01")).json()["total"] == 0


async def test_free_seats_follow_the_segment(client, world):
    await world.insert_booking(world.users[0], world.trip_id, world.seats[0], 0, 1)  # A->B
    await world.insert_booking(world.users[1], world.trip_id, world.seats[1], 0, 2,
                               "HELD", held_for_s=-60)  # expired hold frees the seat
    date = await local_date(world.trip_id)
    assert (await search(client, "A", "B", date)).json()["items"][0]["available_seats"] == 9
    assert (await search(client, "A", "C", date)).json()["items"][0]["available_seats"] == 9
    b_date = await local_date(world.trip_id, minutes=120)
    assert (await search(client, "B", "C", b_date)).json()["items"][0]["available_seats"] == 10


async def test_cancelled_and_past_trips_are_hidden(client, world):
    past = await world.add_trip(hours_ahead=-1)
    cancelled = await world.add_trip(hours_ahead=73, status="CANCELLED")
    for t in (past, cancelled):
        ids = [i["trip_id"] for i in (await search(
            client, "A", "C", await local_date(t))).json()["items"]]
        assert t not in ids


async def test_pagination(client, world):
    date = await local_date(world.trip_id)
    page2 = await search(client, "A", "C", date, page=2)
    assert page2.json()["items"] == [] and page2.json()["total"] == 0
    assert (await search(client, "A", "C", date, page=0)).status_code == 400
    assert (await client.get("/trips", params={"from": "A", "to": "C"})).status_code == 400


async def test_cache_hit_serves_stale_until_ttl(client, world, redis_url, use_redis):
    use_redis(redis_url)
    Redis.from_url(redis_url).flushdb()
    date = await local_date(world.trip_id)

    first = await search(client, "A", "C", date)
    assert first.headers["X-Cache"] == "MISS"
    await world.insert_booking(world.users[0], world.trip_id, world.seats[0], 0, 2)
    second = await search(client, "A", "C", date)
    assert second.headers["X-Cache"] == "HIT"
    # EL trade-off: within the TTL the cached (stale) count is served
    assert second.json() == first.json()
    assert 0 < Redis.from_url(redis_url).ttl(f"search:v1:a:c:{date}:1") <= 5


async def test_redis_down_falls_back_to_db(client, world, use_redis):
    use_redis("redis://127.0.0.1:1/0")  # nothing listens there
    r = await search(client, "A", "C", await local_date(world.trip_id))
    assert r.status_code == 200
    assert r.headers["X-Cache"] == "MISS"
    assert r.json()["items"][0]["trip_id"] == world.trip_id
