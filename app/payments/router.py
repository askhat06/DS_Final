from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse

from app.core.deps import CurrentUser, get_current_user
from app.payments import service
from app.payments.gateway import get_gateway
from app.payments.schemas import PaymentOut, PaymentRequest

router = APIRouter(tags=["payments"])


@router.post(
    "/bookings/{booking_id}/payment",
    response_model=PaymentOut,
    responses={
        402: {"model": PaymentOut, "description": "Declined by the gateway; booking stays HELD"},
        404: {"description": "Booking not found (or not yours)"},
        409: {"description": "Already paid / hold expired / not payable / key in progress"},
        422: {"description": "Idempotency-Key reused with a different request"},
        503: {"description": "Gateway unavailable; retry with the same Idempotency-Key"},
    },
)
async def pay_booking(
    booking_id: int,
    request: Request,
    payload: PaymentRequest | None = None,
    user: CurrentUser = Depends(get_current_user),
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=200,
                                  description="Required. Use a new UUID per payment intent "
                                              "and resend the same one on every retry."),
):
    """FR-7: pay for a HELD booking. On success the booking and its tickets become CONFIRMED.

    Exactly-once: retries with the same Idempotency-Key replay the stored response, and every
    attempt for one booking reuses one gateway reference, so the card is charged at most once.
    """
    code, body = await service.pay(
        gateway=get_gateway(), user_id=user.id, booking_id=booking_id, key=idempotency_key,
        path=request.url.path, req=payload or PaymentRequest())
    return JSONResponse(status_code=code, content=body)
