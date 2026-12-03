from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.deps import CurrentUser, get_current_user

router = APIRouter(tags=["notifications"])


class NotificationOut(BaseModel):
    id: int
    subject: str
    body: str
    created_at: dt.datetime
    read_at: dt.datetime | None


class NotificationListOut(BaseModel):
    items: list[NotificationOut]
    total: int
    unread: int
    page: int
    page_size: int


@router.get("/me/notifications", response_model=NotificationListOut)
async def my_notifications(
    unread_only: bool = False,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user: CurrentUser = Depends(get_current_user),
    s: AsyncSession = Depends(get_session),
):
    """FR-10: my notifications (confirmations, cancellations, trip cancellations, expiries),
    newest first. They arrive asynchronously through the outbox, usually within seconds."""
    where = "user_id = :u" + (" AND read_at IS NULL" if unread_only else "")
    counts = (await s.execute(
        text(f"""SELECT count(*) FILTER (WHERE {where}) AS total,
                        count(*) FILTER (WHERE read_at IS NULL) AS unread
                 FROM notifications WHERE user_id = :u"""), {"u": user.id})).one()
    rows = (await s.execute(
        text(f"""SELECT id, subject, body, created_at, read_at FROM notifications
                 WHERE {where} ORDER BY created_at DESC, id DESC LIMIT :lim OFFSET :off"""),
        {"u": user.id, "lim": page_size, "off": (page - 1) * page_size})).mappings().all()
    return NotificationListOut(items=[NotificationOut(**r) for r in rows], total=counts.total,
                               unread=counts.unread, page=page, page_size=page_size)


@router.post("/me/notifications/{notification_id}/read", response_model=NotificationOut)
async def mark_read(
    notification_id: int,
    user: CurrentUser = Depends(get_current_user),
    s: AsyncSession = Depends(get_session),
):
    """Mark one notification as read. Naturally idempotent: repeating it changes nothing and
    keeps the first read time, so it needs no Idempotency-Key."""
    async with s.begin():
        row = (await s.execute(
            text("""UPDATE notifications SET read_at = COALESCE(read_at, now())
                    WHERE id = :n AND user_id = :u
                    RETURNING id, subject, body, created_at, read_at"""),
            {"n": notification_id, "u": user.id})).mappings().one_or_none()
    if row is None:
        raise HTTPException(404, detail={"code": "notification_not_found",
                                         "message": "Notification not found"})
    return NotificationOut(**row)
