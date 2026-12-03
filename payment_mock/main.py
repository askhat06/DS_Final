"""Simulated payment gateway (part C). Runs as its own container: `payment-mock`.

It behaves like a real provider in the ways that matter for the reliability story:

* Idempotent by `reference`: a second POST /charges with the same reference returns the
  original result and never charges again. The backend uses its payment id as the reference,
  so a retry after a timeout cannot double-charge (NFR-2).
* Deterministic declines via test tokens (like Stripe's): `tok_declined`,
  `tok_insufficient_funds`. Any other `tok_*` is approved.
* Fault injection through POST /_faults, used by the fault-injection tests and the demo:
    - latency_ms     added before every charge / charge lookup / refund
    - fail_next      the next N of those calls answer 503 without doing anything
    - timeout_next   the next N charge calls are processed (recorded or replayed), then the
                     reply hangs for hang_seconds: "the money moved, the client never heard"
    - fail_rate      probability of a 503 on any of those calls (chaos / load tests)

State lives in memory: this is a stand-in for an external system, not part of our database.
Run a single uvicorn worker so that all requests share one store.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import random
from decimal import Decimal
from typing import Literal

from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, Field

DECLINE_TOKENS = {"tok_declined": "card_declined", "tok_insufficient_funds": "insufficient_funds"}
REF_PATTERN = r"^[A-Za-z0-9_\-]{1,100}$"


class ChargeIn(BaseModel):
    reference: str = Field(pattern=REF_PATTERN)
    amount: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    payment_method: str = Field(pattern=r"^tok_[a-z0-9_]{1,40}$")


class ChargeOut(BaseModel):
    reference: str
    amount: Decimal
    status: Literal["APPROVED", "DECLINED"]
    decline_reason: str | None = None
    created_at: dt.datetime


class RefundIn(BaseModel):
    reference: str = Field(pattern=REF_PATTERN)
    charge_reference: str = Field(pattern=REF_PATTERN)
    amount: Decimal = Field(ge=0, max_digits=12, decimal_places=2)


class RefundOut(BaseModel):
    reference: str
    charge_reference: str
    amount: Decimal
    status: Literal["SUCCEEDED"] = "SUCCEEDED"
    created_at: dt.datetime


class Faults(BaseModel):
    latency_ms: int = Field(0, ge=0, le=60_000)
    fail_next: int = Field(0, ge=0)
    timeout_next: int = Field(0, ge=0)
    hang_seconds: float = Field(30.0, ge=0, le=600)
    fail_rate: float = Field(0.0, ge=0, le=1)


class State:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.charges: dict[str, ChargeOut] = {}
        self.refunds: dict[str, RefundOut] = {}
        self.charge_calls = 0
        self.refund_calls = 0
        self.faults = Faults(
            latency_ms=int(os.environ.get("MOCK_LATENCY_MS", "0")),
            fail_rate=float(os.environ.get("MOCK_FAIL_RATE", "0")),
        )


state = State()
app = FastAPI(title="Payment gateway (mock)", version="1.0")


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


async def _before_call() -> None:
    """Latency and 'nothing happened' failures, applied before any state change."""
    f = state.faults
    if f.latency_ms:
        await asyncio.sleep(f.latency_ms / 1000)
    if f.fail_next > 0:
        f.fail_next -= 1
        raise HTTPException(503, "Injected failure")
    if f.fail_rate and random.random() < f.fail_rate:
        raise HTTPException(503, "Injected random failure")


async def _maybe_hang() -> None:
    """'The work is done but the reply is lost': the caller times out after the charge."""
    f = state.faults
    if f.timeout_next > 0:
        f.timeout_next -= 1
        await asyncio.sleep(f.hang_seconds)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


@app.post("/charges", response_model=ChargeOut, status_code=201)
async def create_charge(body: ChargeIn, response: Response) -> ChargeOut:
    state.charge_calls += 1
    await _before_call()
    charge = state.charges.get(body.reference)
    if charge is not None:
        if charge.amount != body.amount:
            raise HTTPException(409, "reference already used with a different amount")
        response.status_code = 200
        response.headers["Idempotent-Replayed"] = "true"
    else:
        reason = DECLINE_TOKENS.get(body.payment_method)
        charge = ChargeOut(reference=body.reference, amount=body.amount,
                           status="DECLINED" if reason else "APPROVED",
                           decline_reason=reason, created_at=_now())
        state.charges[body.reference] = charge
    await _maybe_hang()  # a reply can be lost for a new charge and for a replay alike
    return charge


@app.get("/charges/{reference}", response_model=ChargeOut)
async def get_charge(reference: str) -> ChargeOut:
    await _before_call()
    charge = state.charges.get(reference)
    if charge is None:
        raise HTTPException(404, "charge not found")
    return charge


@app.post("/refunds", response_model=RefundOut, status_code=201)
async def create_refund(body: RefundIn, response: Response) -> RefundOut:
    state.refund_calls += 1
    await _before_call()
    existing = state.refunds.get(body.reference)
    if existing is not None:
        response.status_code = 200
        response.headers["Idempotent-Replayed"] = "true"
        return existing
    charge = state.charges.get(body.charge_reference)
    if charge is None or charge.status != "APPROVED":
        raise HTTPException(409, "no approved charge with this reference")
    already = sum((r.amount for r in state.refunds.values()
                   if r.charge_reference == body.charge_reference), Decimal("0"))
    if already + body.amount > charge.amount:
        raise HTTPException(409, "refund exceeds the charged amount")
    refund = RefundOut(reference=body.reference, charge_reference=body.charge_reference,
                       amount=body.amount, created_at=_now())
    state.refunds[body.reference] = refund
    return refund


@app.get("/_faults", response_model=Faults)
async def get_faults() -> Faults:
    return state.faults


@app.post("/_faults", response_model=Faults)
async def set_faults(body: Faults) -> Faults:
    state.faults = body
    return state.faults


@app.get("/_stats")
async def stats() -> dict:
    approved = [c for c in state.charges.values() if c.status == "APPROVED"]
    return {
        "charge_calls": state.charge_calls,
        "charges": len(state.charges),
        "approved_charges": len(approved),
        "approved_amount": str(sum((c.amount for c in approved), Decimal("0"))),
        "refund_calls": state.refund_calls,
        "refunds": len(state.refunds),
    }


@app.post("/_reset", status_code=204)
async def reset() -> Response:
    state.reset()
    return Response(status_code=204)
