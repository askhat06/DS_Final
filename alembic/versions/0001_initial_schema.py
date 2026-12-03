"""Initial schema: 12 tables, exclusion constraint, partial indexes.

Revision ID: 0001
Revises:
"""
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

STATEMENTS = [
    "CREATE EXTENSION IF NOT EXISTS btree_gist",
    """CREATE TABLE users (
        id            BIGSERIAL PRIMARY KEY,
        email         VARCHAR(254) NOT NULL,
        password_hash VARCHAR(100) NOT NULL,
        role          VARCHAR(10) NOT NULL DEFAULT 'USER',
        created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT uq_users_email UNIQUE (email),
        CONSTRAINT ck_users_role CHECK (role IN ('USER', 'ADMIN'))
    )""",
    """CREATE TABLE stations (
        id   BIGSERIAL PRIMARY KEY,
        name VARCHAR(100) NOT NULL,
        city VARCHAR(100) NOT NULL,
        CONSTRAINT uq_stations_name UNIQUE (name)
    )""",
    """CREATE TABLE routes (
        id   BIGSERIAL PRIMARY KEY,
        code VARCHAR(20) NOT NULL,
        name VARCHAR(200) NOT NULL,
        CONSTRAINT uq_routes_code UNIQUE (code)
    )""",
    # segment_price = price of the leg ARRIVING at this stop from the previous one
    # (0 for stop_idx = 0). Ticket price(i -> j) = sum(segment_price for i < stop_idx <= j).
    """CREATE TABLE route_stops (
        route_id          BIGINT  NOT NULL REFERENCES routes(id) ON DELETE CASCADE,
        stop_idx          INTEGER NOT NULL,
        station_id        BIGINT  NOT NULL REFERENCES stations(id),
        segment_price     NUMERIC(10,2) NOT NULL DEFAULT 0,
        minutes_from_start INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (route_id, stop_idx),
        CONSTRAINT uq_route_stops_station UNIQUE (route_id, station_id),
        CONSTRAINT ck_route_stops_idx CHECK (stop_idx >= 0),
        CONSTRAINT ck_route_stops_price CHECK (segment_price >= 0)
    )""",
    """CREATE TABLE buses (
        id           BIGSERIAL PRIMARY KEY,
        plate_number TEXT    NOT NULL,
        seat_count   INTEGER NOT NULL,
        CONSTRAINT uq_buses_plate UNIQUE (plate_number),
        CONSTRAINT ck_buses_seats CHECK (seat_count > 0)
    )""",
    """CREATE TABLE seats (
        id          BIGSERIAL PRIMARY KEY,
        bus_id      BIGINT  NOT NULL REFERENCES buses(id) ON DELETE CASCADE,
        seat_number INTEGER NOT NULL,
        CONSTRAINT uq_seats_bus_number UNIQUE (bus_id, seat_number)
    )""",
    """CREATE TABLE trips (
        id           BIGSERIAL PRIMARY KEY,
        route_id     BIGINT NOT NULL REFERENCES routes(id),
        bus_id       BIGINT NOT NULL REFERENCES buses(id),
        departure_at TIMESTAMPTZ NOT NULL,
        status       TEXT NOT NULL DEFAULT 'SCHEDULED',
        CONSTRAINT ck_trips_status CHECK (status IN ('SCHEDULED', 'CANCELLED', 'COMPLETED'))
    )""",
    "CREATE INDEX ix_trips_route_departure ON trips (route_id, departure_at)",
    """CREATE TABLE bookings (
        id              BIGSERIAL PRIMARY KEY,
        user_id         BIGINT NOT NULL REFERENCES users(id),
        status          TEXT   NOT NULL,
        hold_expires_at TIMESTAMPTZ,
        total_amount    NUMERIC(10,2) NOT NULL,
        created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT ck_bookings_status
            CHECK (status IN ('HELD', 'CONFIRMED', 'CANCELLED', 'EXPIRED')),
        CONSTRAINT ck_bookings_total CHECK (total_amount >= 0)
    )""",
    # used by the hold-expiry worker (FR-10)
    "CREATE INDEX ix_bookings_held_expiry ON bookings (hold_expires_at) WHERE status = 'HELD'",
    # used by FR-9
    "CREATE INDEX ix_bookings_user ON bookings (user_id, status, created_at DESC)",
    """CREATE TABLE tickets (
        id             BIGSERIAL PRIMARY KEY,
        booking_id     BIGINT  NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
        trip_id        BIGINT  NOT NULL REFERENCES trips(id),
        seat_id        BIGINT  NOT NULL REFERENCES seats(id),
        from_idx       INTEGER NOT NULL,
        to_idx         INTEGER NOT NULL,
        passenger_name TEXT    NOT NULL,
        price          NUMERIC(10,2) NOT NULL,
        status         TEXT    NOT NULL,
        CONSTRAINT ck_tickets_range  CHECK (from_idx < to_idx),
        CONSTRAINT ck_tickets_status
            CHECK (status IN ('HELD', 'CONFIRMED', 'CANCELLED', 'EXPIRED')),
        CONSTRAINT ck_tickets_price  CHECK (price >= 0),
        CONSTRAINT no_overlapping_segments
            EXCLUDE USING gist (trip_id WITH =, seat_id WITH =,
                                int4range(from_idx, to_idx) WITH &&)
            WHERE (status IN ('HELD', 'CONFIRMED'))
    )""",
    "CREATE INDEX ix_tickets_booking ON tickets (booking_id)",
    "CREATE INDEX ix_tickets_trip_seat ON tickets (trip_id, seat_id)",
    """CREATE TABLE payments (
        id          BIGSERIAL PRIMARY KEY,
        booking_id  BIGINT NOT NULL REFERENCES bookings(id),
        kind        TEXT   NOT NULL,
        amount      NUMERIC(10,2) NOT NULL,
        status      TEXT   NOT NULL,
        gateway_ref TEXT,
        created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT uq_payments_gateway_ref UNIQUE (gateway_ref),
        CONSTRAINT ck_payments_kind   CHECK (kind IN ('CHARGE', 'REFUND')),
        CONSTRAINT ck_payments_status CHECK (status IN ('PENDING', 'SUCCEEDED', 'FAILED')),
        CONSTRAINT ck_payments_amount CHECK (amount >= 0)
    )""",
    "CREATE INDEX ix_payments_booking ON payments (booking_id)",
    """CREATE TABLE idempotency_keys (
        user_id       BIGINT NOT NULL REFERENCES users(id),
        key           TEXT   NOT NULL,
        request_hash  TEXT   NOT NULL,
        status        TEXT   NOT NULL,
        response_code INTEGER,
        response_body JSONB,
        created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (user_id, key),
        CONSTRAINT ck_idem_status CHECK (status IN ('IN_PROGRESS', 'DONE'))
    )""",
    "CREATE INDEX ix_idempotency_created ON idempotency_keys (created_at)",
    """CREATE TABLE outbox_events (
        id           BIGSERIAL PRIMARY KEY,
        aggregate_id BIGINT NOT NULL,
        type         TEXT   NOT NULL,
        payload      JSONB  NOT NULL,
        created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
        sent_at      TIMESTAMPTZ
    )""",
    "CREATE INDEX ix_outbox_unsent ON outbox_events (created_at) WHERE sent_at IS NULL",
]

TABLES = [
    "outbox_events", "idempotency_keys", "payments", "tickets", "bookings", "trips",
    "seats", "buses", "route_stops", "routes", "stations", "users",
]


def upgrade() -> None:
    for stmt in STATEMENTS:
        op.execute(stmt)


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
