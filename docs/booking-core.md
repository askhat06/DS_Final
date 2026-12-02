# Booking core (part B)

FR-5 `GET /trips/{id}/seats?from=&to=` · FR-6 `POST /bookings` · FR-8 `POST /bookings/{id}/cancel` ·
FR-9 `GET /me/bookings?status=` + Alembic migration `0001` (all 12 tables), seed, ERD (`docs/ERD.md`).

Code: `app/booking/` (domain, schemas, availability, service, router), `app/core/errors.py`
(IntegrityError 23P01 -> 409, 422 -> 400), `app/core/idempotency.py` (Idempotency-Key).
Tests: `tests/booking/` (unit + integration on real PostgreSQL). k6: `benchmarks/k6_booking.js`.

## Run
```bash
uv sync
export DATABASE_URL=postgresql+asyncpg://bus:bus@localhost:5432/bus JWT_SECRET=change-me
sh scripts/migrate_and_seed.sh            # alembic upgrade head + idempotent seed
uvicorn app.main:app --reload             # /docs
export TEST_DATABASE_URL=postgresql+asyncpg://bus:bus@localhost:5432/bus_test   # else Docker/testcontainers
uv run pytest --cov=app
```
Seed logins: `admin@example.com / Admin123!`, `user1..3@example.com / User123!`.
Seed ids: stations 1..6, trips 1..28, seats 1..135.

## Contracts with the other owners
* A: `route_stops.segment_price` = price of the leg **arriving** at that stop (stop 0 = 0);
  ticket price i->j = sum for `i < stop_idx <= j`. FR-5 `from`/`to` are **station ids**.
  Trip cancel (FR-3) should lock the trip row `FOR UPDATE` (hold takes it `FOR SHARE`), then
  cancel its bookings/tickets. The `trips` table is created by migration `0001`
  (columns: id, route_id, bus_id, departure_at, status SCHEDULED|CANCELLED|COMPLETED) - add the ORM model
  to `app/catalog/models.py` to match. Do not add `create_all()`; schema is owned by Alembic.
* C: expiry worker sets `HELD` + `hold_expires_at < now()` bookings and their tickets to `EXPIRED`.
  Payment locks the booking row `FOR UPDATE`, checks `HELD` and not expired, then sets booking+tickets
  `CONFIRMED`. Cancel writes a simulated `REFUND` payment and an outbox event `booking.cancelled`.
  `app/core/idempotency.py` is reusable (`execute(user_id, key, method, path, body, work)`).
* Lock order: trip (SHARE) -> seats (UPDATE, ascending id) -> expired bookings (UPDATE SKIP LOCKED).
