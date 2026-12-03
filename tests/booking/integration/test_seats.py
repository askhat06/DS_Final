

async def test_all_free(client, world):
    r = await client.get(f"/trips/{world.trip_id}/seats",
                         params={"from": world.A, "to": world.C})
    assert r.status_code == 200
    body = r.json()
    assert body["free_count"] == 10 and body["price"] == "8000.00"
    assert (body["from_idx"], body["to_idx"]) == (0, 2)


async def test_segment_independence(client, world):
    await world.insert_booking(world.users[0], world.trip_id, world.seats[0], 0, 1)
    ab = (await client.get(f"/trips/{world.trip_id}/seats",
                           params={"from": world.A, "to": world.B})).json()
    bc = (await client.get(f"/trips/{world.trip_id}/seats",
                           params={"from": world.B, "to": world.C})).json()
    ac = (await client.get(f"/trips/{world.trip_id}/seats",
                           params={"from": world.A, "to": world.C})).json()
    assert ab["free_count"] == 9 and bc["free_count"] == 10 and ac["free_count"] == 9
    assert ab["price"] == "5000.00" and bc["price"] == "3000.00"


async def test_expired_hold_counts_as_free(client, world):
    await world.insert_booking(world.users[0], world.trip_id, world.seats[0], 0, 2,
                               status="HELD", held_for_s=-5)
    body = (await client.get(f"/trips/{world.trip_id}/seats",
                             params={"from": world.A, "to": world.C})).json()
    assert body["free_count"] == 10


async def test_errors(client, world):
    p = {"from": world.A, "to": world.C}
    assert (await client.get("/trips/99999/seats", params=p)).status_code == 404
    assert (await client.get(f"/trips/{world.trip_id}/seats",
                             params={"from": world.C, "to": world.A})).status_code == 400
    assert (await client.get(f"/trips/{world.trip_id}/seats",
                             params={"from": 9999, "to": world.C})).status_code == 400
    assert (await client.get(f"/trips/{world.trip_id}/seats")).status_code == 400  # missing
    cancelled = await world.add_trip(status="CANCELLED")
    assert (await client.get(f"/trips/{cancelled}/seats", params=p)).status_code == 409
    departed = await world.add_trip(hours_ahead=-1)
    assert (await client.get(f"/trips/{departed}/seats", params=p)).status_code == 409
