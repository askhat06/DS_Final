"""Payments and reliability (part C): payment guards, outbox retry state, notifications.

* payments.updated_at + partial index: the reconciler finds PENDING rows that nobody touched
  for a while (the replica that created them probably died mid-payment).
* Two partial UNIQUE indexes make "charged at most once" a database invariant, the same way
  the exclusion constraint makes "sold at most once" one:
    - at most one PENDING charge per booking (retries reuse it, so its gateway_ref is stable);
    - at most one SUCCEEDED charge per booking.
* outbox_events.attempts / last_error / next_attempt_at: a failing event is retried with
  backoff instead of blocking the relay; nothing is ever dropped (at-least-once).
* notifications: the in-app inbox filled by the outbox relay. UNIQUE(event_id, user_id) makes
  the consumer idempotent, so an event delivered twice still produces one notification.

Revision ID: 0002
Revises: 0001
"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

UPGRADE = [
    "ALTER TABLE payments ADD COLUMN updated_at TIMESTAMPTZ NOT NULL DEFAULT now()",
    "CREATE INDEX ix_payments_pending ON payments (updated_at) WHERE status = 'PENDING'",
    """CREATE UNIQUE INDEX uq_payments_one_pending_charge ON payments (booking_id)
       WHERE kind = 'CHARGE' AND status = 'PENDING'""",
    """CREATE UNIQUE INDEX uq_payments_one_succeeded_charge ON payments (booking_id)
       WHERE kind = 'CHARGE' AND status = 'SUCCEEDED'""",
    "ALTER TABLE outbox_events ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE outbox_events ADD COLUMN last_error TEXT",
    "ALTER TABLE outbox_events ADD COLUMN next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now()",
    "ALTER TABLE outbox_events ADD CONSTRAINT ck_outbox_attempts CHECK (attempts >= 0)",
    """CREATE TABLE notifications (
        id         BIGSERIAL PRIMARY KEY,
        user_id    BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        event_id   BIGINT NOT NULL REFERENCES outbox_events(id) ON DELETE CASCADE,
        subject    TEXT   NOT NULL,
        body       TEXT   NOT NULL,
        created_at TIMESTAMPTZ NOT NULL,
        read_at    TIMESTAMPTZ,
        CONSTRAINT uq_notifications_event_user UNIQUE (event_id, user_id)
    )""",
    "CREATE INDEX ix_notifications_user ON notifications (user_id, created_at DESC, id DESC)",
]

DOWNGRADE = [
    "DROP TABLE IF EXISTS notifications",
    "ALTER TABLE outbox_events DROP CONSTRAINT IF EXISTS ck_outbox_attempts",
    "ALTER TABLE outbox_events DROP COLUMN IF EXISTS next_attempt_at",
    "ALTER TABLE outbox_events DROP COLUMN IF EXISTS last_error",
    "ALTER TABLE outbox_events DROP COLUMN IF EXISTS attempts",
    "DROP INDEX IF EXISTS uq_payments_one_succeeded_charge",
    "DROP INDEX IF EXISTS uq_payments_one_pending_charge",
    "DROP INDEX IF EXISTS ix_payments_pending",
    "ALTER TABLE payments DROP COLUMN IF EXISTS updated_at",
]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE:
        op.execute(stmt)
