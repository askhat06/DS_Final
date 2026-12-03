from tests.booking.integration.conftest import token


async def test_list_filter_and_pagination(client, world):
    u, other = world.users[0], world.users[1]
    ids = []
    for i, st in enumerate(["HELD", "CONFIRMED", "CONFIRMED", "CANCELLED"]):
        ids.append(await world.insert_booking(
            u, world.trip_id, world.seats[i], 0, 1, status=st,
            held_for_s=600 if st == "HELD" else None))
    await world.insert_booking(other, world.trip_id, world.seats[9], 0, 1)
    h = token(u)

    r = (await client.get("/me/bookings", headers=h)).json()
    assert r["total"] == 4 and [b["id"] for b in r["items"]] == ids[::-1]
    assert r["items"][0]["tickets"][0]["seat_number"] == 4

    r = (await client.get("/me/bookings", params={"status": "CONFIRMED"}, headers=h)).json()
    assert r["total"] == 2 and all(b["status"] == "CONFIRMED" for b in r["items"])

    r = (await client.get("/me/bookings", params={"page": 2, "page_size": 3}, headers=h)).json()
    assert len(r["items"]) == 1 and r["total"] == 4

    assert (await client.get("/me/bookings", params={"status": "BOGUS"}, headers=h)
            ).status_code == 400
    assert (await client.get("/me/bookings", params={"page": 0}, headers=h)
            ).status_code == 400
    assert (await client.get("/me/bookings")).status_code == 401
