"""FR-2 stations/routes and FR-3 trip creation, admin only."""
import datetime as dt

from tests.booking.integration.conftest import token


def admin(w):
    return token(w.users[2], "ADMIN")


async def test_admin_endpoints_need_admin_role(client, world):
    body = {"name": "Z", "city": "Z"}
    assert (await client.post("/admin/stations", json=body)).status_code == 401
    r = await client.post("/admin/stations", json=body, headers=token(world.users[0]))
    assert r.status_code == 403


async def test_station_crud(client, world):
    h = admin(world)
    r = await client.post("/admin/stations", json={"name": "Taraz AV", "city": "Taraz"},
                          headers=h)
    assert r.status_code == 201
    sid = r.json()["id"]

    dup = await client.post("/admin/stations", json={"name": "Taraz AV", "city": "X"},
                            headers=h)
    assert dup.status_code == 409 and dup.json()["detail"]["code"] == "station_exists"

    r = await client.put(f"/admin/stations/{sid}", json={"name": "Taraz-2", "city": "Taraz"},
                         headers=h)
    assert r.status_code == 200 and r.json()["name"] == "Taraz-2"

    names = [s["name"] for s in (await client.get("/admin/stations", headers=h)).json()]
    assert names == ["A", "B", "C", "Taraz-2"]

    assert (await client.delete(f"/admin/stations/{sid}", headers=h)).status_code == 204
    assert (await client.delete(f"/admin/stations/{sid}", headers=h)).status_code == 404


async def test_station_on_a_route_cannot_be_deleted(client, world):
    r = await client.delete(f"/admin/stations/{world.A}", headers=admin(world))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "station_in_use"


async def test_create_route_with_stops(client, world):
    h = admin(world)
    body = {"code": "R2", "name": "C-A", "stops": [
        {"station_id": world.C, "segment_price": 0, "minutes_from_start": 0},
        {"station_id": world.A, "segment_price": "7500.50", "minutes_from_start": 300},
    ]}
    r = await client.post("/admin/routes", json=body, headers=h)
    assert r.status_code == 201
    route = r.json()
    assert [(s["stop_idx"], s["station_id"]) for s in route["stops"]] == [
        (0, world.C), (1, world.A)]
    assert route["stops"][1]["segment_price"] == "7500.50"

    assert (await client.get(f"/admin/routes/{route['id']}", headers=h)).json() == route
    dup = await client.post("/admin/routes", json=body, headers=h)
    assert dup.status_code == 409 and dup.json()["detail"]["code"] == "route_exists"


async def test_create_route_validation(client, world):
    h = admin(world)
    unknown = {"code": "R3", "name": "x", "stops": [
        {"station_id": world.A, "segment_price": 0, "minutes_from_start": 0},
        {"station_id": 999999, "segment_price": 10, "minutes_from_start": 60},
    ]}
    r = await client.post("/admin/routes", json=unknown, headers=h)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "station_not_found"

    one_stop = {"code": "R3", "name": "x", "stops": unknown["stops"][:1]}
    assert (await client.post("/admin/routes", json=one_stop, headers=h)).status_code == 400


async def test_route_with_trips_cannot_be_deleted(client, world):
    r = await client.delete(f"/admin/routes/{world.route_id}", headers=admin(world))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "route_in_use"


async def test_create_trip(client, world):
    h = admin(world)
    dep = (dt.datetime.now(dt.UTC) + dt.timedelta(days=2)).isoformat()
    r = await client.post("/admin/trips", headers=h, json={
        "route_id": world.route_id, "bus_id": world.bus_id, "departure_at": dep})
    assert r.status_code == 201
    trip = r.json()
    assert trip["status"] == "SCHEDULED"
    assert (await client.get(f"/admin/trips/{trip['id']}", headers=h)).json() == trip

    # the new trip is immediately bookable through the booking module (FR-5)
    seats = await client.get(f"/trips/{trip['id']}/seats",
                             params={"from": world.A, "to": world.C})
    assert seats.status_code == 200 and seats.json()["free_count"] == 10


async def test_create_trip_rejects_bad_input(client, world):
    h = admin(world)
    future = (dt.datetime.now(dt.UTC) + dt.timedelta(days=2)).isoformat()
    past = (dt.datetime.now(dt.UTC) - dt.timedelta(minutes=1)).isoformat()
    base = {"route_id": world.route_id, "bus_id": world.bus_id}

    r = await client.post("/admin/trips", headers=h, json={**base, "departure_at": past})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "departure_in_past"
    r = await client.post("/admin/trips", headers=h,
                          json={**base, "bus_id": 999999, "departure_at": future})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "bus_not_found"
    r = await client.post("/admin/trips", headers=h,
                          json={**base, "route_id": 999999, "departure_at": future})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "route_not_found"
    naive = {**base, "departure_at": "2030-01-01T10:00:00"}  # no timezone
    assert (await client.post("/admin/trips", headers=h, json=naive)).status_code == 400


async def test_list_buses_and_trips(client, world):
    h = admin(world)
    buses = (await client.get("/admin/buses", headers=h)).json()
    assert buses == [{"id": world.bus_id, "plate_number": "B1", "seat_count": 10}]

    cancelled = await world.add_trip(hours_ahead=100, status="CANCELLED")
    await world.insert_booking(world.users[0], world.trip_id, world.seats[0], 0, 2)
    trips = (await client.get("/admin/trips", headers=h)).json()
    assert [(t["id"], t["active_bookings"], t["route_code"], t["bus_plate"]) for t in trips] == [
        (world.trip_id, 1, "R1", "B1"), (cancelled, 0, "R1", "B1")]

    only = await client.get("/admin/trips", params={"status": "CANCELLED"}, headers=h)
    assert [t["id"] for t in only.json()] == [cancelled]
    assert (await client.get("/admin/trips", params={"status": "nope"}, headers=h)
            ).status_code == 400
