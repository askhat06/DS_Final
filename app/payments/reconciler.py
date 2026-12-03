"""Resolve payments left PENDING by a request that died (replica killed, DB lost mid-flight).

A PENDING row untouched for `payment_reconcile_after_seconds` has no live owner: a request's
whole gateway budget (attempts x timeout + backoff) is far shorter, and a retry that reuses
the row refreshes `updated_at`. For each such row:

* CHARGE: ask the gateway what happened to its reference, then run the normal
  `service.finalize` (approved -> confirm or refund; declined -> FAILED; unknown -> FAILED,
  nothing was charged). `finalize` re-checks staleness under the row locks, so a client retry
  that grabbed the row in the meantime wins and the reconciler backs off.
* REFUND: resend it (the gateway deduplicates on the reference) and mark it SUCCEEDED.

No row lock is held while talking to the gateway; candidates are read without locks and
every replica may run this at once; the locked re-check in `finalize` makes that safe.
"""
from __future__ import annotations

import logging
from decimal import Decimal

from sqlalchemy import text

from app.core.db import SessionLocal
from app.payments import service
from app.payments.gateway import GatewayUnavailable, PaymentGateway

log = logging.getLogger(__name__)


async def reconcile_pending(gateway: PaymentGateway, *, older_than_seconds: int,
                            batch_size: int = 20) -> int:
    """Returns the number of payments resolved in this pass."""
    async with SessionLocal() as s:
        rows = (await s.execute(
            text("""SELECT p.id, p.kind, p.amount, p.gateway_ref, p.booking_id
                    FROM payments p
                    WHERE p.status = 'PENDING'
                      AND p.updated_at < now() - make_interval(secs => :age)
                    ORDER BY p.updated_at LIMIT :n"""),
            {"age": older_than_seconds, "n": batch_size})).all()

    resolved = 0
    for row in rows:
        try:
            if row.kind == "CHARGE":
                resolved += await _resolve_charge(gateway, row.id, row.gateway_ref,
                                                  older_than_seconds)
            else:
                resolved += await _resolve_refund(gateway, row)
        except GatewayUnavailable as exc:
            log.warning("reconcile payment %s postponed: %s", row.id, exc)
    return resolved


async def _resolve_charge(gateway: PaymentGateway, payment_id: int, ref: str,
                          older_than_seconds: int) -> int:
    result = await gateway.get_charge(ref)
    async with SessionLocal() as s, s.begin():
        outcome = await service.finalize(s, payment_id, result,
                                         stale_after_seconds=older_than_seconds)
    if outcome is None:
        return 0
    log.info("reconciled charge %s -> HTTP-equivalent %s", ref, outcome.code)
    if outcome.refund is not None:
        await service.send_refund(gateway, outcome.refund)
    return 1


async def _resolve_refund(gateway: PaymentGateway, row) -> int:
    async with SessionLocal() as s:
        charge_ref = (await s.execute(
            text("""SELECT gateway_ref FROM payments
                    WHERE booking_id = :b AND kind = 'CHARGE' AND :ref = 'rfd_' || gateway_ref"""),
            {"b": row.booking_id, "ref": row.gateway_ref})).scalar_one_or_none()
    if charge_ref is None:
        log.error("refund %s has no matching charge; leaving it for an operator", row.gateway_ref)
        return 0
    done = await service.send_refund(gateway, service.PendingRefund(
        row.id, row.gateway_ref, charge_ref, Decimal(row.amount)))
    return int(done)
