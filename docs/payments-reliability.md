# Payments and reliability (part C)

FR-7 `POST /bookings/{id}/payment` · FR-10 hold-expiry worker, outbox relay, notifications
(`GET /me/notifications`, `POST /me/notifications/{id}/read`) · payment-mock gateway ·
payment reconciler · Idempotency-Key module · `docker-compose.yml`, `Dockerfile`, CI,
fault-injection and k6 tests.

Code: `app/payments/` (gateway client, service, router, reconciler), `app/notifications/`
(messages, relay, router), `app/workers/` (expiry, runner), `app/core/idempotency.py`,
`payment_mock/`, migration `alembic/versions/0002_payments_reliability.py`.
Tests: `tests/payments/`, `tests/notifications/`, `tests/workers/`.
Load and chaos: `benchmarks/k6_*.js`, `scripts/chaos_kill_replica.sh`,
`scripts/check_payments.sql`, results in `benchmarks/results/`.

## Schema changes (part C migrations)

Migration `0002_payments_reliability.py` adds to the 12 tables of `0001` (see `docs/ERD.md`):

```mermaid
erDiagram
    users ||--o{ notifications : receives
    outbox_events ||--o{ notifications : "delivered as"
    notifications { bigint id PK
                    bigint user_id FK
                    bigint event_id FK "UK(event_id, user_id)"
                    text subject
                    text body
                    timestamptz created_at
                    timestamptz read_at }
```

* `notifications`: in-app inbox filled by the outbox relay; `UNIQUE(event_id, user_id)` makes
  redelivery of an event harmless (idempotent consumer). Subject/body are a snapshot of the
  message as sent; the event type is reached through `event_id` (3NF).
* Partial UNIQUE indexes on `payments(booking_id)`: one `PENDING` and one `SUCCEEDED` charge
  per booking at most. Migration `0003_one_live_charge.py` replaces them with a single
  `uq_payments_one_live_charge ... WHERE kind = 'CHARGE' AND status IN ('PENDING',
  'SUCCEEDED')`: at most one live charge per booking, so a double charge is impossible at
  the database level.
* `payments.updated_at` (+ partial index on `PENDING` rows) for the reconciler.
* `outbox_events.attempts / last_error / next_attempt_at` for retry with backoff.

## HLD: deployment (docker compose)

```mermaid
flowchart TB
    client([Client: REST + JWT]) -->|":8080"| nginx[nginx<br/>least_conn, passive health checks]
    nginx --> app1[app1<br/>API + workers]
    nginx --> app2[app2<br/>API + workers]
    nginx --> app3[app3<br/>API + workers]
    app1 & app2 & app3 -->|row locks, SKIP LOCKED,<br/>outbox| pg[(PostgreSQL 16<br/>source of truth, PC/EC)]
    app1 & app2 & app3 -->|search cache, PA/EL| redis[(Redis 7)]
    app1 & app2 & app3 -->|charges / refunds<br/>idempotent by reference| mock[payment-mock<br/>fault injection]
    migrate[migrate<br/>one-shot: alembic + seed] --> pg
```

Start order is enforced by health checks: postgres, redis, payment-mock healthy -> `migrate`
exits 0 -> app1..app3 healthy (`GET /health`) -> nginx. Only `migrate` runs Alembic (it has
no migration lock, so three replicas must not each run it). `pgdata` is the only persistent
volume; Redis is a pure cache with persistence disabled. One image serves the replicas,
`migrate` and `payment-mock`.

## LLD: payment flow (FR-7)

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant A as API replica
    participant DB as PostgreSQL
    participant G as payment-mock
    C->>A: POST /bookings/42/payment<br/>Idempotency-Key: K
    A->>DB: claim K (INSERT idempotency_keys ... ON CONFLICT)
    alt K finished before
        DB-->>A: stored code + body
        A-->>C: replay (same response)
    end
    rect rgb(235, 242, 255)
    note over A,DB: tx 1
    A->>DB: trip FOR SHARE, booking FOR UPDATE
    A->>DB: PENDING charge exists? reuse it : INSERT PENDING (gateway_ref chg_<id>)
    end
    A->>G: POST /charges {reference: chg_<id>, amount}
    note over A,G: no DB locks held; timeout + retries<br/>with the SAME reference
    alt gateway unreachable after retries
        A->>DB: release K (PENDING stays)
        A-->>C: 503 + Retry-After (client retries with K)
    end
    G-->>A: APPROVED / DECLINED (replayed if seen before)
    rect rgb(235, 242, 255)
    note over A,DB: tx 2
    A->>DB: trip FOR SHARE, booking FOR UPDATE, payment FOR UPDATE
    alt approved and booking HELD
        A->>DB: payment SUCCEEDED, booking + tickets CONFIRMED,<br/>outbox booking.confirmed, K = DONE(200)
    else approved but booking EXPIRED/CANCELLED meanwhile
        A->>DB: payment SUCCEEDED, REFUND PENDING, K = DONE(409)
    else declined
        A->>DB: payment FAILED, outbox payment.failed, K = DONE(402)
    end
    end
    A-->>C: 200 / 402 / 409
    opt compensation
        A->>G: POST /refunds {reference: rfd_chg_<id>}
        A->>DB: REFUND SUCCEEDED, outbox payment.refunded
    end
```

```mermaid
classDiagram
    class PaymentRouter {
        +pay_booking(booking_id, PaymentRequest, Idempotency-Key)
    }
    class PaymentService {
        +pay(gateway, user_id, booking_id, key, path, req)
        +start_attempt(session, user_id, booking_id) Attempt
        +finalize(session, payment_id, ChargeResult?, stale_after?) Outcome?
        +send_refund(gateway, PendingRefund) bool
    }
    class PaymentGateway {
        +charge(reference, amount, method) ChargeResult
        +get_charge(reference) ChargeResult?
        +refund(reference, charge_reference, amount)
        -_call() retries + backoff + asyncio.timeout
    }
    class Reconciler {
        +reconcile_pending(gateway, older_than_seconds) int
    }
    class Idempotency {
        +claim(user_id, key, hash) replay?
        +mark_done(session, user_id, key, code, body)
        +release(user_id, key)
        +purge_expired(ttl_hours) int
    }
    class OutboxRelay {
        +relay_once(batch_size) int
    }
    class ExpiryWorker {
        +expire_holds(batch_size) int
    }
    class Workers {
        +start()
        +stop()
    }
    PaymentRouter --> PaymentService
    PaymentService --> PaymentGateway
    PaymentService --> Idempotency
    Reconciler --> PaymentService : same finalize()
    Reconciler --> PaymentGateway
    Workers --> ExpiryWorker
    Workers --> OutboxRelay
    Workers --> Reconciler
    Workers --> Idempotency : purge
```

## Guarantees and why they hold

**Exactly-once charge (NFR-2).** Three layers:
1. Idempotency-Key: same key + finished request -> the stored response (no work at all);
   same key in progress -> 409; same key, different body -> 422. The stored response is
   written in the same transaction as the business change.
   A key stuck IN_PROGRESS for 60 s can be taken over by a retry. Each claim carries an
   ownership token (the row's `created_at`), and `mark_done` / `release` only act while
   the key still has it: an overtaken request can neither delete the new owner's key nor
   store its result - its transaction rolls back with 409, so the work happens once.
2. One gateway reference per attempt: the booking's PENDING charge is reused by every
   retry, duplicate or concurrent request (even with a new key), so the gateway sees the
   same `chg_<id>` and replays its first answer.
3. Database invariant (migration 0003): the partial UNIQUE index
   `uq_payments_one_live_charge ON payments (booking_id) WHERE kind = 'CHARGE' AND status
   IN ('PENDING', 'SUCCEEDED')` allows one live charge per booking. Failed attempts are
   unlimited. The booking row lock serialises the normal flow, so the index is the safety
   net for writes that bypass it or a bug; if it fires, `start_attempt` catches the unique
   violation and answers like a retry (reuse the PENDING charge, or 409
   `booking_already_paid`), never 500. The index protects our records; the gateway
   reference protects the money.

**Why the gateway call is outside the transaction.** Holding a booking lock during a
network call of up to ~7 s would block cancellations and the trip-cancel flow. The price
is a window in which the booking can expire or be cancelled; `finalize` closes it with a
compensating refund, so money is never kept for seats the user did not get.

**A HELD booking whose hold just lapsed is still confirmed.** Seat ownership is defined by
the ticket rows, protected by the exclusion constraint. Until someone expires the booking
(under its row lock, which we hold), no other hold can take those seats.

**Replica dies mid-payment.** The PENDING row stays. The reconciler (every replica, every
30 s) takes rows untouched for 60 s: longer than a request's whole gateway budget
(3 attempts x 2 s + backoff), and a client retry refreshes `updated_at`. It asks the
gateway about the reference and runs the same `finalize`, re-checking staleness under the
row locks, so a client retry that reclaimed the row always wins.

**Lock order** (shared with parts A and B): trip `FOR SHARE` -> booking `FOR UPDATE` ->
payment `FOR UPDATE`. Trip cancel takes the trip `FOR UPDATE` first; B's cancel locks only
the booking. Workers use `SKIP LOCKED` and never wait. No cycle, no deadlock.

**One clock.** Every time comparison (`hold_expires_at > now()`, departure, staleness) runs
in PostgreSQL, so three replicas with drifting clocks cannot disagree.

**Hold expiry (NFR-6).** `SELECT ... WHERE status='HELD' AND hold_expires_at < now()
FOR UPDATE SKIP LOCKED LIMIT 100` every 15 s on each replica: a booking is expired once,
by one replica, and a seat is back on sale at most ~15 s after its TTL (B's hold path also
frees lapsed holds inline).

**Notifications: at-least-once + idempotent consumer.** Events are written in the business
transaction (transactional outbox). The relay claims them with `SKIP LOCKED`, delivers each
in a savepoint and sets `sent_at` in the same transaction. A crash after delivery but
before commit means redelivery; `UNIQUE(event_id, user_id)` turns that into one
notification. A failing event gets `attempts`, `last_error` and an exponential
`next_attempt_at` (2 s ... 5 min) and never blocks the others. Nothing is dropped.

**PostgreSQL unreachable.** Booking and payment fail with `503 database_unavailable` and
`Retry-After` (PC: no guessing). Workers log one line per tick and resume by themselves.

## CAP / PACELC (part C side)

| Path | Partition (P) | Else (E) |
|---|---|---|
| Payment | C: if the DB is unreachable -> 503; if the gateway is unreachable -> 503, charge stays PENDING and is resolved by retry or reconciler | C over L: two short transactions with row locks around the gateway call |
| Notifications | A: events wait in the outbox and are delivered later | L: asynchronous, normally within ~2 s |
| Hold expiry | A: a lapsed hold is released by any live replica | L: up to one worker interval (15 s) late; the hold path frees it inline anyway |

## Payment-mock (fault injection)

`POST http://localhost:8090/_faults` (bound to 127.0.0.1 only):

```bash
curl -X POST localhost:8090/_faults -H 'content-type: application/json' \
     -d '{"timeout_next": 3, "hang_seconds": 30}'   # charge recorded, replies lost
curl -X POST localhost:8090/_faults -H 'content-type: application/json' \
     -d '{"fail_rate": 0.3, "latency_ms": 20}'      # 30 % 503s
curl -X POST localhost:8090/_faults -H 'content-type: application/json' -d '{}'  # reset
curl localhost:8090/_stats                           # charge calls vs real charges
```

Card tokens: `tok_visa` (any `tok_*`) is approved; `tok_declined`, `tok_insufficient_funds`
are declined (402, booking stays HELD, pay again with a new key).

## Measured results (`benchmarks/results/`, local compose stack)

| Check | Target | Measured |
|---|---|---|
| NFR-2 exactly-once under faults | 0 double charges | 30 % gateway 503s: 859 charge calls -> 601 charges for 601 bookings, audit 0 violations |
| NFR-3 search | p95 < 150 ms at 100 RPS | p95 4.31 ms, 0 % errors (mostly Redis hits) |
| NFR-4 booking writes | p95 < 400 ms at 20 RPS | hold p95 7.9 ms, payment p95 9.55 ms |
| NFR-5 replica killed | < 1 % errors | 0 % of 2705 requests; max 2.02 s |
| NFR-7 clean boot | < 2 min | 86 s from a fresh clone (image built from scratch), 27 s with cached layers |
| NFR-8 coverage | >= 70 % | 96 % (pytest-cov) |

Bottleneck found by the failover run: requests that reach the killed replica wait for
nginx `proxy_connect_timeout 2s` before failing over (max latency 2.02 s). Lowering it
would shorten that tail.

## Settings

`PAYMENT_GATEWAY_URL`, `PAYMENT_GATEWAY_TIMEOUT_SECONDS=2`, `PAYMENT_GATEWAY_MAX_ATTEMPTS=3`,
`PAYMENT_GATEWAY_BACKOFF_SECONDS=0.2`, `PAYMENT_RECONCILE_AFTER_SECONDS=60`,
`WORKERS_ENABLED=true`, `HOLD_EXPIRY_INTERVAL_SECONDS=15`, `OUTBOX_RELAY_INTERVAL_SECONDS=2`,
`RECONCILE_INTERVAL_SECONDS=30`, `IDEMPOTENCY_TTL_HOURS=24`.
