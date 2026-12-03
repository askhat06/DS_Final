from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class PaymentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payment_method: str = Field(
        "tok_visa", pattern=r"^tok_[a-z0-9_]{1,40}$",
        description="Simulated card token. `tok_declined` and `tok_insufficient_funds` are "
                    "declined by the mock gateway; any other `tok_*` is approved.")


class PaymentOut(BaseModel):
    payment_id: int
    booking_id: int
    status: Literal["SUCCEEDED", "FAILED"]
    amount: Decimal
    gateway_ref: str
    booking_status: Literal["HELD", "CONFIRMED", "CANCELLED", "EXPIRED"]
    decline_reason: str | None = None
    created_at: dt.datetime
