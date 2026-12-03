"""HTTP client for the (simulated) payment gateway, with timeouts and safe retries.

Why retries are safe here: every call carries a `reference` that the gateway deduplicates on.
A charge whose reply was lost is retried with the SAME reference, so the gateway answers with
the original result instead of charging again.

Retry policy: timeouts, connection errors, 429 and 5xx are retried with exponential backoff
and full jitter, up to `max_attempts`. Other 4xx are bugs on our side and are not retried.
Each attempt is capped by `asyncio.timeout`, not only by httpx's per-phase timeouts, so a
slowly dripping response cannot stretch one attempt past `timeout` seconds.
If every attempt fails, `GatewayUnavailable` is raised and the caller decides what to do
(the payment stays PENDING and is retried later with the same reference).
"""
from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass
from decimal import Decimal

import httpx

from app.core.config import get_settings

log = logging.getLogger(__name__)
APPROVED = "APPROVED"
DECLINED = "DECLINED"


class GatewayUnavailable(Exception):
    """The gateway could not be reached or kept failing; the outcome is unknown."""


class GatewayRejected(Exception):
    """The gateway refused the request itself (a non-retryable 4xx)."""


@dataclass(frozen=True)
class ChargeResult:
    reference: str
    status: str  # APPROVED | DECLINED
    amount: Decimal
    decline_reason: str | None = None

    @property
    def approved(self) -> bool:
        return self.status == APPROVED


class _Retryable(Exception):
    pass


class PaymentGateway:
    def __init__(self, base_url: str, *, timeout: float, max_attempts: int,
                 backoff: float, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.timeout = timeout
        self.max_attempts = max(1, max_attempts)
        self.backoff = backoff
        self._client = httpx.AsyncClient(base_url=base_url, timeout=timeout, transport=transport)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def charge(self, reference: str, amount: Decimal, payment_method: str) -> ChargeResult:
        data = await self._call("POST", "/charges", json={
            "reference": reference, "amount": str(amount), "payment_method": payment_method})
        return _charge_result(data)

    async def get_charge(self, reference: str) -> ChargeResult | None:
        """None means the gateway never saw this reference (nothing was charged)."""
        data = await self._call("GET", f"/charges/{reference}", allow_404=True)
        return None if data is None else _charge_result(data)

    async def refund(self, reference: str, charge_reference: str, amount: Decimal) -> None:
        await self._call("POST", "/refunds", json={
            "reference": reference, "charge_reference": charge_reference, "amount": str(amount)})

    async def _call(self, method: str, path: str, *, json: dict | None = None,
                    allow_404: bool = False) -> dict | None:
        last: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                async with asyncio.timeout(self.timeout):
                    resp = await self._client.request(method, path, json=json)
                if resp.status_code == 429 or resp.status_code >= 500:
                    raise _Retryable(f"HTTP {resp.status_code}")
                if allow_404 and resp.status_code == 404:
                    return None
                if resp.status_code >= 400:
                    raise GatewayRejected(f"{method} {path}: HTTP {resp.status_code} {resp.text}")
                return resp.json()
            except (TimeoutError, httpx.TimeoutException, httpx.TransportError, _Retryable) as exc:
                last = exc
                log.warning("gateway %s %s attempt %d/%d failed: %r",
                            method, path, attempt, self.max_attempts, exc)
                if attempt < self.max_attempts:
                    await asyncio.sleep(random.uniform(0, self.backoff * 2 ** (attempt - 1)))
        raise GatewayUnavailable(f"{method} {path} failed after {self.max_attempts} attempts: "
                                 f"{last!r}")


def _charge_result(data: dict) -> ChargeResult:
    return ChargeResult(reference=data["reference"], status=data["status"],
                        amount=Decimal(str(data["amount"])),
                        decline_reason=data.get("decline_reason"))


_gateway: PaymentGateway | None = None


def get_gateway() -> PaymentGateway:
    """Process-wide client (one connection pool per replica)."""
    global _gateway
    if _gateway is None:
        s = get_settings()
        _gateway = PaymentGateway(
            s.payment_gateway_url, timeout=s.payment_gateway_timeout_seconds,
            max_attempts=s.payment_gateway_max_attempts,
            backoff=s.payment_gateway_backoff_seconds)
    return _gateway


def set_gateway(gateway: PaymentGateway | None) -> None:
    """Swap the client (tests point it at the in-process mock)."""
    global _gateway
    _gateway = gateway


async def close_gateway() -> None:
    global _gateway
    if _gateway is not None:
        await _gateway.aclose()
        _gateway = None
