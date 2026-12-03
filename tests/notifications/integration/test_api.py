"""GET /me/notifications and POST /me/notifications/{id}/read."""
import json

from sqlalchemy import text

from app.core.db import SessionLocal
from tests.booking.integration.conftest import token
from tests.payments.integration.fixtures import scalar


async def _notify(user_id: int, n: int) -> list[int]:
    ids = []
    async with SessionLocal() as s, s.begin():
        for i in range(n):
            event = (await s.execute(text(
                "INSERT INTO outbox_events (aggregate_id, type, payload, sent_at) "
                "VALUES (:i, 'booking.expired', CAST(:p AS jsonb), now()) RETURNING id"),
                {"i": i, "p": json.dumps({"booking_id": i})})).scalar_one()
            ids.append((await s.execute(text(
                "INSERT INTO notifications (user_id, event_id, subject, body, created_at) "
                "VALUES (:u, :e, :s, 'b', now() + make_interval(secs => :i)) RETURNING id"),
                {"u": user_id, "e": event, "s": f"n{i}", "i": i})).scalar_one())
    return ids


async def test_list_is_newest_first_paginated_and_private(client, world):
    await _notify(world.users[0], 5)
    await _notify(world.users[1], 2)

    r = await client.get("/me/notifications", params={"page_size": 2, "page": 2},
                         headers=token(world.users[0]))

    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 5 and body["unread"] == 5 and body["page"] == 2
    assert [n["subject"] for n in body["items"]] == ["n2", "n1"]


async def test_mark_read_is_idempotent_and_filters_work(client, world):
    ids = await _notify(world.users[0], 3)
    h = token(world.users[0])

    first = await client.post(f"/me/notifications/{ids[0]}/read", headers=h)
    again = await client.post(f"/me/notifications/{ids[0]}/read", headers=h)
    assert first.status_code == again.status_code == 200
    assert first.json()["read_at"] is not None and first.json() == again.json()

    unread = (await client.get("/me/notifications", params={"unread_only": True},
                               headers=h)).json()
    assert unread["total"] == 2 and unread["unread"] == 2
    assert ids[0] not in {n["id"] for n in unread["items"]}


async def test_cannot_read_someone_elses_notification(client, world):
    ids = await _notify(world.users[0], 1)
    r = await client.post(f"/me/notifications/{ids[0]}/read", headers=token(world.users[1]))
    assert r.status_code == 404
    assert await scalar("SELECT count(*) FROM notifications WHERE read_at IS NOT NULL") == 0


async def test_requires_authentication(client, world):
    assert (await client.get("/me/notifications")).status_code == 401
