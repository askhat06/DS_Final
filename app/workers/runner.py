"""Background workers: plain asyncio tasks started in each replica's FastAPI lifespan.

No message broker: the replicas coordinate through PostgreSQL row locks (FOR UPDATE SKIP
LOCKED), so running the same job on all three at once is safe and killing any replica loses
no work - another replica picks the rows up on its next tick.

A failing pass is logged and retried on the next tick; it never kills the loop.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.core import idempotency
from app.core.config import Settings
from app.core.db_errors import DB_UNAVAILABLE_ERRORS
from app.notifications.relay import relay_once
from app.payments.gateway import get_gateway
from app.payments.reconciler import reconcile_pending
from app.workers.expiry import expire_holds

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Job:
    name: str
    interval: float
    run: Callable[[], Awaitable[int]]


def jobs(settings: Settings) -> list[Job]:
    return [
        Job("hold-expiry", settings.hold_expiry_interval_seconds,
            lambda: expire_holds(settings.hold_expiry_batch_size)),
        Job("outbox-relay", settings.outbox_relay_interval_seconds,
            lambda: relay_once(settings.outbox_batch_size)),
        Job("payment-reconciler", settings.reconcile_interval_seconds,
            lambda: reconcile_pending(
                get_gateway(), older_than_seconds=settings.payment_reconcile_after_seconds)),
        Job("idempotency-purge", settings.idempotency_purge_interval_seconds,
            lambda: idempotency.purge_expired(settings.idempotency_ttl_hours)),
    ]


async def _loop(job: Job, stop: asyncio.Event) -> None:
    # random start offset so the replicas do not all tick at the same instant
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=random.uniform(0, job.interval))
    while not stop.is_set():
        try:
            done = await job.run()
            if done:
                log.info("%s: processed %d", job.name, done)
        except DB_UNAVAILABLE_ERRORS as exc:  # outage: one line per tick, not a traceback
            log.warning("%s: database unavailable (%s), retrying next tick", job.name,
                        type(exc).__name__)
        except Exception:
            log.exception("%s: pass failed, retrying next tick", job.name)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=job.interval)


class Workers:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task] = []

    def start(self) -> None:
        for job in jobs(self._settings):
            self._tasks.append(asyncio.create_task(_loop(job, self._stop), name=job.name))
        log.info("background workers started: %s", ", ".join(t.get_name() for t in self._tasks))

    async def stop(self) -> None:
        self._stop.set()
        # let the current pass finish (its transaction commits or rolls back cleanly)
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
