"""Retry policy of the gateway client, against a scripted httpx.MockTransport."""
import asyncio
from decimal import Decimal

import httpx
import pytest

from app.payments.gateway import GatewayRejected, GatewayUnavailable, PaymentGateway

APPROVED = {"reference": "chg_1", "amount": "100.00", "status": "APPROVED",
            "decline_reason": None, "created_at": "2026-12-03T00:00:00Z"}


def scripted(*steps):
    """Each step is a status code, a dict (200 JSON), an exception, or 'hang'."""
    calls: list[httpx.Request] = []
    queue = list(steps)

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        step = queue.pop(0)
        if step == "hang":
            await asyncio.sleep(5)
        if isinstance(step, Exception):
            raise step
        if isinstance(step, dict):
            return httpx.Response(200, json=step)
        return httpx.Response(step, text="boom")

    return httpx.MockTransport(handler), calls


def client(transport, attempts=3, timeout=0.1) -> PaymentGateway:
    return PaymentGateway("http://gw", timeout=timeout, max_attempts=attempts, backoff=0,
                          transport=transport)


async def test_success_first_try_sends_reference_and_exact_amount():
    transport, calls = scripted(APPROVED)
    result = await client(transport).charge("chg_1", Decimal("100.00"), "tok_visa")
    assert result.approved and result.amount == Decimal("100.00")
    assert len(calls) == 1
    assert calls[0].read() == b'{"reference":"chg_1","amount":"100.00","payment_method":"tok_visa"}'


@pytest.mark.parametrize("failure", [
    503, 500, 429, httpx.ConnectError("refused"), httpx.ReadTimeout("slow"), "hang"])
async def test_transient_failures_are_retried_with_the_same_body(failure):
    transport, calls = scripted(failure, APPROVED)
    result = await client(transport).charge("chg_1", Decimal("100.00"), "tok_visa")
    assert result.approved and len(calls) == 2
    assert calls[0].read() == calls[1].read()


async def test_gives_up_after_max_attempts():
    transport, calls = scripted(503, "hang", httpx.ConnectError("x"))
    with pytest.raises(GatewayUnavailable):
        await client(transport).charge("chg_1", Decimal("1"), "tok_visa")
    assert len(calls) == 3


async def test_client_errors_are_not_retried():
    transport, calls = scripted(409)
    with pytest.raises(GatewayRejected):
        await client(transport).charge("chg_1", Decimal("1"), "tok_visa")
    assert len(calls) == 1


async def test_get_charge_404_means_never_charged():
    transport, _ = scripted(404)
    assert await client(transport).get_charge("chg_9") is None


async def test_declined_result():
    transport, _ = scripted({**APPROVED, "status": "DECLINED", "decline_reason": "card_declined"})
    result = await client(transport).charge("chg_1", Decimal("100.00"), "tok_declined")
    assert not result.approved and result.decline_reason == "card_declined"


async def test_one_attempt_is_capped_by_the_timeout():
    transport, _ = scripted("hang")
    loop = asyncio.get_running_loop()
    start = loop.time()
    with pytest.raises(GatewayUnavailable):
        await client(transport, attempts=1, timeout=0.1).charge("c", Decimal("1"), "tok_visa")
    assert loop.time() - start < 1
