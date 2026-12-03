# Intercity Bus Ticketing Backend

CSS4004 Distributed Systems final project. A distributed backend that sells intercity bus
seats in Kazakhstan per route segment without ever selling a seat twice or charging a
payment twice, under concurrent buyers, client retries and replica restarts.

Three stateless FastAPI replicas behind nginx share one PostgreSQL 16 (source of truth),
Redis 7 (search cache) and a simulated payment gateway.

## Run (one command)

Requirements: Docker with Compose v2.

```bash
git clone https://github.com/askhat06/DS_Final.git && cd DS_Final
docker compose up --build
```

Everything is healthy in well under two minutes. Then:

| URL | What |
|---|---|
| http://localhost:8080 | web UI |
| http://localhost:8080/docs | Swagger UI (OpenAPI spec at `/openapi.json`) |
| http://localhost:8080/api/... | REST API (e.g. `/api/trips?from=Almaty&to=Astana&date=YYYY-MM-DD`) |
| http://localhost:8090/_stats | payment-mock: charge calls vs real charges |

Seeded logins: `admin@example.com / Admin123!`, `user1..3@example.com / User123!`.
Stations, two routes, three buses and a week of trips are seeded by the one-shot `migrate`
container (Alembic migrations, then an idempotent seed).

Check the main user journey end to end (login, search, hold, pay, retry, notification):

```bash
python3 scripts/smoke.py
```

Stop and wipe the data: `docker compose down -v`.
To use your own JWT secret, put `JWT_SECRET=...` in a `.env` file (see `.env.example`).

The backend image is also published to GitHub Container Registry for linux/amd64 and
linux/arm64 (`.github/workflows/release.yml`): `:main` follows the main branch, release
tags `vX.Y.Z` add `:X.Y.Z` and `:latest`.

```bash
docker pull ghcr.io/askhat06/ds_final:latest
```

## Tests

```bash
uv sync
uv run pytest --cov             # needs Docker (testcontainers) or TEST_DATABASE_URL
uv run ruff check .
```

Unit tests cover the pure business rules; integration tests run every endpoint against a
real PostgreSQL (each test starts from a truncated schema); concurrency and
fault-injection tests cover double selling, exactly-once payment, replica crashes and
worker races. CI (`.github/workflows/ci.yml`) runs lint, the tests with a 70 % coverage
gate, and a clean `docker compose up` followed by the smoke test.

## Load and chaos tests

```bash
docker compose up -d --build --wait
K6="docker run --rm --network bus-ticketing_default -v $PWD/benchmarks:/b grafana/k6"
$K6 run -e BASE_URL=http://nginx /b/k6_search.js     # NFR-3
$K6 run -e BASE_URL=http://nginx /b/k6_payment.js    # NFR-4, hold + pay
sh scripts/chaos_kill_replica.sh app2 & $K6 run -e BASE_URL=http://nginx /b/k6_failover.js  # NFR-5
docker compose exec -T postgres psql -U bus -d bus < scripts/check_payments.sql  # audit
```

Recorded results are in `benchmarks/results/`.

## Documentation

| Part | Doc |
|---|---|
| A: auth, catalog, trip search, nginx | [docs/catalog.md](docs/catalog.md) |
| B: seat availability, holds, cancellation, schema | [docs/booking-core.md](docs/booking-core.md), [docs/ERD.md](docs/ERD.md) |
| C: payments, idempotency, workers, notifications, compose, CI | [docs/payments-reliability.md](docs/payments-reliability.md) |

## Repository layout

```
app/            FastAPI application
  auth/ catalog/        part A
  booking/              part B
  payments/ notifications/ workers/   part C
  core/                 config, DB, security, errors, idempotency
payment_mock/   simulated payment gateway (its own container)
alembic/        migrations (0001 schema, 0002 payments/outbox/notifications)
scripts/        migrate + seed, smoke test, chaos script, payment audit
nginx/ frontend/        load balancer config, web UI
benchmarks/     k6 scenarios and results
tests/          unit, integration, concurrency and fault-injection tests
```
