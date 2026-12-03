"""One live charge per booking: a single partial UNIQUE index for PENDING and SUCCEEDED.

0002 had two separate indexes (at most one PENDING, at most one SUCCEEDED charge). They
still allowed a PENDING charge next to a SUCCEEDED one, so an inconsistent booking (HELD
but already charged, e.g. after a write that bypassed the API) could be charged again and
only fail afterwards, when the second charge was marked SUCCEEDED. One index over both
states forbids starting a new charge while one is in flight or already succeeded.
PENDING -> SUCCEEDED is an UPDATE of the same row, so the normal flow is unaffected.

Revision ID: 0003
Revises: 0002
"""
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_payments_one_pending_charge")
    op.execute("DROP INDEX IF EXISTS uq_payments_one_succeeded_charge")
    op.execute("""CREATE UNIQUE INDEX uq_payments_one_live_charge ON payments (booking_id)
                  WHERE kind = 'CHARGE' AND status IN ('PENDING', 'SUCCEEDED')""")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_payments_one_live_charge")
    op.execute("""CREATE UNIQUE INDEX uq_payments_one_pending_charge ON payments (booking_id)
                  WHERE kind = 'CHARGE' AND status = 'PENDING'""")
    op.execute("""CREATE UNIQUE INDEX uq_payments_one_succeeded_charge ON payments (booking_id)
                  WHERE kind = 'CHARGE' AND status = 'SUCCEEDED'""")
