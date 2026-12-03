"""Idempotency-Key support for the booking endpoints.

Contract (matches the proposal): same key + finished request -> stored response replayed;
same key still running -> 409; same key with a different body -> 422.
The stored response is written in the SAME transaction as the business change, so a crash
can never leave "work done but key unfinished".

Single-transaction endpoints use `execute`. Multi-step flows (payment: DB -> gateway -> DB)
use the building blocks directly: `claim` before the first step, `mark_done` inside the final
transaction, `release` when the request fails and the client should be allowed to retry.
Rows older than `idempotency_ttl_hours` are deleted by `purge_expired` (background worker).

Ownership: an IN_PROGRESS key older than STALE_AFTER_SECONDS can be taken over by a retry.
Every claim therefore gets a token (the row's created_at at claim time), and `mark_done` /
`release` act only while the key still carries that token. A request that was overtaken
can neither delete the new owner's key nor store its own result: `mark_done` raises, so
its transaction rolls back and the work is done once, by the new owner.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import SessionLocal

Work = Callable[[AsyncSession], Awaitable[tuple[int, dict[str, Any]]]]
STALE_AFTER_SECONDS = 60


@dataclass(frozen=True)
class Claim:
    """Either a stored response to replay, or ownership of the key (token)."""
    replay: tuple[int, dict] | None = None
    token: dt.datetime | None = None


class KeyTakenOver(HTTPException):
    def __init__(self) -> None:
        super().__init__(409, "This request took too long and was superseded by a retry "
                              "with the same Idempotency-Key")


def request_hash(method: str, path: str, body: Any) -> str:
    canon = json.dumps([method, path, body], sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canon.encode()).hexdigest()


async def claim(user_id: int, key: str, req_hash: str) -> Claim:
    async with SessionLocal() as s, s.begin():
        inserted = (await s.execute(
            text("""INSERT INTO idempotency_keys (user_id, key, request_hash, status)
                    VALUES (:u, :k, :h, 'IN_PROGRESS')
                    ON CONFLICT (user_id, key) DO NOTHING RETURNING created_at"""),
            {"u": user_id, "k": key, "h": req_hash},
        )).scalar_one_or_none()
        if inserted is not None:
            return Claim(token=inserted)
        row = (await s.execute(
            text("""SELECT request_hash, status, response_code, response_body,
                           (now() - created_at) > make_interval(secs => :stale) AS stale
                    FROM idempotency_keys WHERE user_id = :u AND key = :k FOR UPDATE"""),
            {"u": user_id, "k": key, "stale": STALE_AFTER_SECONDS},
        )).one()
        if row.request_hash != req_hash:
            raise HTTPException(422, "Idempotency-Key reused with a different request body")
        if row.status == "DONE":
            return Claim(replay=(row.response_code, row.response_body))
        if row.stale:  # the original attempt died mid-flight: take the key over
            token = (await s.execute(
                text("UPDATE idempotency_keys SET created_at = now() "
                     "WHERE user_id = :u AND key = :k RETURNING created_at"),
                {"u": user_id, "k": key})).scalar_one()
            return Claim(token=token)
        raise HTTPException(409, "A request with this Idempotency-Key is still in progress")


async def release(user_id: int, key: str, token: dt.datetime) -> None:
    """Forget a failed attempt so the client can retry - only if we still own the key."""
    async with SessionLocal() as s, s.begin():
        await s.execute(
            text("DELETE FROM idempotency_keys WHERE user_id = :u AND key = :k "
                 "AND status = 'IN_PROGRESS' AND created_at = :t"),
            {"u": user_id, "k": key, "t": token})


async def mark_done(s: AsyncSession, user_id: int, key: str, token: dt.datetime,
                    code: int, payload: dict[str, Any]) -> None:
    """Store the final response. Call it inside the transaction that commits the work.
    Raises KeyTakenOver if a retry took the key over meanwhile: the caller's transaction
    then rolls back instead of committing the work a second time."""
    result = await s.execute(
        text("""UPDATE idempotency_keys
                SET status = 'DONE', response_code = :c, response_body = CAST(:b AS jsonb)
                WHERE user_id = :u AND key = :k AND status = 'IN_PROGRESS'
                  AND created_at = :t"""),
        {"c": code, "b": json.dumps(payload), "u": user_id, "k": key, "t": token},
    )
    if result.rowcount != 1:
        raise KeyTakenOver()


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

    claimed = await claim(user_id, key, request_hash(method, path, body))
    if claimed.replay is not None:
        return claimed.replay
    assert claimed.token is not None
    try:
        async with SessionLocal() as s, s.begin():
            code, payload = await work(s)
            await mark_done(s, user_id, key, claimed.token, code, payload)
            return code, payload
    except BaseException:
        await release(user_id, key, claimed.token)  # failures are not cached: a retry re-runs
        raise
