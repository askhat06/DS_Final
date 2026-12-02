# ERD (12 tables)

```mermaid
erDiagram
    users ||--o{ bookings : places
    users ||--o{ idempotency_keys : owns
    stations ||--o{ route_stops : "is a stop"
    routes ||--|{ route_stops : has
    routes ||--o{ trips : scheduled_as
    buses ||--o{ seats : has
    buses ||--o{ trips : operates
    trips ||--o{ tickets : sells
    seats ||--o{ tickets : reserved_by
    bookings ||--|{ tickets : contains
    bookings ||--o{ payments : "charged / refunded by"
    bookings ||--o{ outbox_events : "emits (aggregate_id)"

    users { bigint id PK
            text email UK
            text password_hash
            text role "USER|ADMIN" }
    stations { bigint id PK
               text name UK
               text city }
    routes { bigint id PK
             text code UK
             text name }
    route_stops { bigint route_id PK,FK
                  int stop_idx PK
                  bigint station_id FK
                  numeric segment_price "leg ARRIVING at this stop"
                  int minutes_from_start }
    buses { bigint id PK
            text plate_number UK
            int seat_count }
    seats { bigint id PK
            bigint bus_id FK
            int seat_number "UK(bus_id, seat_number)" }
    trips { bigint id PK
            bigint route_id FK
            bigint bus_id FK
            timestamptz departure_at
            text status "SCHEDULED|CANCELLED|COMPLETED" }
    bookings { bigint id PK
               bigint user_id FK
               text status "HELD|CONFIRMED|CANCELLED|EXPIRED"
               timestamptz hold_expires_at
               numeric total_amount
               timestamptz created_at }
    tickets { bigint id PK
              bigint booking_id FK
              bigint trip_id FK
              bigint seat_id FK
              int from_idx
              int to_idx "CHECK from_idx < to_idx"
              text passenger_name
              numeric price "snapshot"
              text status }
    payments { bigint id PK
               bigint booking_id FK
               text kind "CHARGE|REFUND"
               numeric amount
               text status
               text gateway_ref UK }
    idempotency_keys { bigint user_id PK,FK
                       text key PK
                       text request_hash
                       text status "IN_PROGRESS|DONE"
                       int response_code
                       jsonb response_body }
    outbox_events { bigint id PK
                    bigint aggregate_id
                    text type
                    jsonb payload
                    timestamptz sent_at }
```

## Defence notes (PC/EC side)

* **Two independent guards against double selling.**
  1. Application: `SELECT ... FOR UPDATE` on the `seats` rows (ascending id) serialises all
     buyers of a seat; then an overlap check `from_idx < :to AND to_idx > :from`.
  2. Database: `EXCLUDE USING gist (trip_id WITH =, seat_id WITH =, int4range(from_idx,to_idx) WITH &&)
     WHERE status IN ('HELD','CONFIRMED')` (extension `btree_gist`) rejects overlaps even if (1)
     has a bug; SQLSTATE `23P01` is mapped to HTTP 409.
* **Isolation level:** `READ COMMITTED` is enough because correctness comes from the row lock +
  constraint, not from snapshot validation; it avoids serialization-failure retries.
* **Lock order:** trip (`FOR SHARE`) -> seats (`FOR UPDATE`, sorted) -> expired-hold bookings
  (`FOR UPDATE SKIP LOCKED`). Cancel/payment lock only the booking row, so no lock cycle exists.
* **Normalisation:** `segment_price` lives once in `route_stops`; `tickets.price` is a snapshot of
  the price paid. `trip_id` is on `tickets` so the exclusion constraint needs no join.
* **Partial indexes:** `bookings(hold_expires_at) WHERE status='HELD'` (expiry worker),
  `outbox_events(created_at) WHERE sent_at IS NULL` (relay).
