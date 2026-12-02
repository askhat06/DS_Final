# Catalog, admin and search (part A)

FR-1 `POST /auth/register`, `POST /auth/login` (JWT HS256, roles USER/ADMIN) ·
FR-2 `/admin/stations`, `/admin/routes` · FR-3 `POST /admin/trips`, `POST /admin/trips/{id}/cancel` ·
FR-4 `GET /trips?from=<city>&to=<city>&date=YYYY-MM-DD&page=N`, `GET /cities` ·
`GET /admin/trips`, `GET /admin/buses` · nginx LB `nginx/` · web UI `frontend/`.

Code: `app/auth/`, `app/core/security.py`, `app/core/deps.py`, `app/catalog/`
(models, schemas, admin, trips, search, cache). Tests: `tests/catalog/` (unit + integration on
real PostgreSQL and Redis; they reuse the booking-core fixtures).

## Behaviour
* Admin endpoints need an ADMIN token (401 without a token, 403 for USER). Duplicate
  name/code -> 409 `*_exists`; deleting a station/route that is still used -> 409 `*_in_use`.
* Route stops are given in travel order; stop 0 has price 0 and minute 0, minutes strictly
  increase, a station appears once. `segment_price` = leg arriving at that stop.
* Trip cancel (one transaction): trip `FOR UPDATE` -> its HELD/CONFIRMED bookings `FOR UPDATE`
  (ascending id) -> bookings + tickets `CANCELLED` -> 100% `REFUND` (gateway_ref
  `refund-booking-{id}`) for CONFIRMED -> outbox `booking.cancelled` per booking
  (`reason: trip_cancelled`) + one `trip.cancelled`. A second cancel -> 409.
* Search matches cities case-insensitively; `date` is the local day (Asia/Almaty) of the
  departure from the origin stop. Each item has the segment price, free seats for that segment
  and `from_station_id`/`to_station_id` for `GET /trips/{id}/seats`.

## Consistency choices (CAP / PACELC)
* Search is **PA/EL**: Redis cache-aside, TTL `SEARCH_CACHE_TTL_SECONDS` (5 s). Redis errors or
  timeouts (200 ms) count as a miss, so a Redis outage costs latency, not availability. Free-seat
  counts in search may be up to 5 s stale; the seat map and the hold itself are always exact.
  `X-Cache: HIT|MISS` shows the path.
* Trip cancel is **PC/EC**: row locks in the agreed order, so no hold can slip in after a cancel.

## Settings
`REDIS_URL` (unset = cache off), `SEARCH_CACHE_TTL_SECONDS=5`, `SEARCH_PAGE_SIZE=20`,
`SEARCH_TIMEZONE=Asia/Almaty`, `JWT_SECRET`, `JWT_TTL_MINUTES`.

## Web UI (`frontend/`)
Plain HTML + ES modules, no build step, served by nginx at `/`; the API is reached via `/api/...`.
Screens of part A: sign in / sign up, trip search, admin (stations, routes, trips).
Seat selection, booking and payment screens belong to parts B and C; a search result already
carries `trip_id`, `from_station_id`, `to_station_id` for `GET /api/trips/{id}/seats`.
Code layout: `js/api.js` (fetch + error messages), `js/auth.js` (JWT in localStorage),
`js/app.js` (hash router), `js/views/*.js` (one file per area).

## For docker-compose (part C)
nginx expects services `app1`, `app2`, `app3` on port 8000. Mount `./nginx` as `/etc/nginx/conf.d`
and `./frontend` as `/usr/share/nginx/html`, and start nginx after the apps are healthy (`/health`).
App containers need `REDIS_URL=redis://redis:6379/0`.
Payment (FR-7) should lock the trip `FOR SHARE` before the booking row, as holds do; locking the
booking first and the trip second could deadlock with trip cancel.
