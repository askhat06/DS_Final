"""Idempotency-Key support for the booking endpoints.

Contract (matches the proposal): same key + finished request -> stored response replayed;
same key still running -> 409; same key with a different body -> 422.
The stored response is written in the SAME transaction as the business change, so a crash
can never leave "work done but key unfinished".

Single-transaction endpoints use `execute`. Multi-step flows (payment: DB -> gateway -> DB)
use the building blocks directly: `claim` before the first step, `mark_done` inside the final
transaction, `release` when the request fails and the client should be allowed to retry.
Rows older than `idempotency_ttl_hours` are deleted by `purge_expired` (background worker).
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import SessionLocal

Work = Callable[[AsyncSession], Awaitable[tuple[int, dict[str, Any]]]]
STALE_AFTER_SECONDS = 60


def request_hash(method: str, path: str, body: Any) -> str:
    canon = json.dumps([method, path, body], sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canon.encode()).hexdigest()


async def claim(user_id: int, key: str, req_hash: str) -> tuple[int, dict] | None:
    async with SessionLocal() as s, s.begin():
        inserted = await s.execute(
            text("""INSERT INTO idempotency_keys (user_id, key, request_hash, status)
                    VALUES (:u, :k, :h, 'IN_PROGRESS')
                    ON CONFLICT (user_id, key) DO NOTHING RETURNING 1"""),
            {"u": user_id, "k": key, "h": req_hash},
        )
        if inserted.first():
            return None
        row = (await s.execute(
            text("""SELECT request_hash, status, response_code, response_body,
                           (now() - created_at) > make_interval(secs => :stale) AS stale
                    FROM idempotency_keys WHERE user_id = :u AND key = :k FOR UPDATE"""),
            {"u": user_id, "k": key, "stale": STALE_AFTER_SECONDS},
        )).one()
        if row.request_hash != req_hash:
            raise HTTPException(422, "Idempotency-Key reused with a different request body")
        if row.status == "DONE":
            return row.response_code, row.response_body
        if row.stale:  # the original attempt died mid-flight: take the key over
            await s.execute(
                text("UPDATE idempotency_keys SET created_at = now() "
                     "WHERE user_id = :u AND key = :k"), {"u": user_id, "k": key})
            return None
        raise HTTPException(409, "A request with this Idempotency-Key is still in progress")


async def release(user_id: int, key: str) -> None:
    async with SessionLocal() as s, s.begin():
        await s.execute(
            text("DELETE FROM idempotency_keys "
                 "WHERE user_id = :u AND key = :k AND status = 'IN_PROGRESS'"),
            {"u": user_id, "k": key})


async def mark_done(
    s: AsyncSession, user_id: int, key: str, code: int, payload: dict[str, Any]
) -> None:
    """Store the final response. Call it inside the transaction that commits the work."""
    await s.execute(
        text("""UPDATE idempotency_keys
                SET status = 'DONE', response_code = :c, response_body = CAST(:b AS jsonb)
                WHERE user_id = :u AND key = :k"""),
        {"c": code, "b": json.dumps(payload), "u": user_id, "k": key},
    )


async def purge_expired(ttl_hours: int) -> int:
    """Delete keys older than the TTL. Safe to run on every replica at once."""
    async with SessionLocal() as s, s.begin():
        result = await s.execute(
            text("DELETE FROM idempotency_keys "
                 "WHERE created_at < now() - make_interval(hours => :h)"),
            {"h": ttl_hours},
        )
        return result.rowcount or 0


async def execute(
    *, user_id: int, key: str | None, method: str, path: str, body: Any, work: Work
) -> tuple[int, dict[str, Any]]:
    """Run `work` in one transaction, with idempotent replay when `key` is given."""
    if key is None:
        async with SessionLocal() as s, s.begin():
            return await work(s)

    replay = await claim(user_id, key, request_hash(method, path, body))
    if replay is not None:
        return replay
    try:
        async with SessionLocal() as s, s.begin():
            code, payload = await work(s)
            await mark_done(s, user_id, key, code, payload)
            return code, payload
    except BaseException:
        await release(user_id, key)  # failed requests are not cached: a retry re-runs
        raise
