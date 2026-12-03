"""The payment-mock service itself: idempotency by reference, declines, refunds, faults."""
import asyncio

import httpx
import pytest
import pytest_asyncio

from payment_mock.main import Faults, state
from payment_mock.main import app as mock_app


@pytest_asyncio.fixture
async def gw():
    state.reset()
    state.faults = Faults()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mock_app),
                                 base_url="http://mock") as c:
        yield c


def charge(ref="chg_1", amount="100.00", method="tok_visa"):
    return {"reference": ref, "amount": amount, "payment_method": method}


async def test_same_reference_is_charged_once(gw):
    first = await gw.post("/charges", json=charge())
    second = await gw.post("/charges", json=charge())
    assert first.status_code == 201 and second.status_code == 200
    assert second.headers["Idempotent-Replayed"] == "true"
    assert first.json() == second.json()
    stats = (await gw.get("/_stats")).json()
    assert stats["charge_calls"] == 2 and stats["approved_charges"] == 1


async def test_same_reference_with_another_amount_is_rejected(gw):
    await gw.post("/charges", json=charge())
    assert (await gw.post("/charges", json=charge(amount="5.00"))).status_code == 409


@pytest.mark.parametrize(("token", "reason"), [
    ("tok_declined", "card_declined"), ("tok_insufficient_funds", "insufficient_funds")])
async def test_decline_tokens(gw, token, reason):
    body = (await gw.post("/charges", json=charge(method=token))).json()
    assert body["status"] == "DECLINED" and body["decline_reason"] == reason


async def test_lookup(gw):
    assert (await gw.get("/charges/chg_1")).status_code == 404
    await gw.post("/charges", json=charge())
    assert (await gw.get("/charges/chg_1")).json()["status"] == "APPROVED"


async def test_refund_rules(gw):
    await gw.post("/charges", json=charge())
    await gw.post("/charges", json=charge(ref="chg_2", method="tok_declined"))
    ok = {"reference": "rfd_1", "charge_reference": "chg_1", "amount": "60.00"}
    assert (await gw.post("/refunds", json=ok)).status_code == 201
    assert (await gw.post("/refunds", json=ok)).status_code == 200  # replay, not a 2nd refund
    too_much = {"reference": "rfd_2", "charge_reference": "chg_1", "amount": "50.00"}
    assert (await gw.post("/refunds", json=too_much)).status_code == 409
    declined = {"reference": "rfd_3", "charge_reference": "chg_2", "amount": "1.00"}
    assert (await gw.post("/refunds", json=declined)).status_code == 409
    assert (await gw.get("/_stats")).json()["refunds"] == 1


async def test_fail_next_does_nothing_and_answers_503(gw):
    await gw.post("/_faults", json={"fail_next": 2})
    assert (await gw.post("/charges", json=charge())).status_code == 503
    assert (await gw.get("/charges/chg_1")).status_code == 503
    assert state.charges == {}
    assert (await gw.post("/charges", json=charge())).status_code == 201


async def test_timeout_next_records_the_charge_then_hangs(gw):
    await gw.post("/_faults", json={"timeout_next": 1, "hang_seconds": 5})
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.2):
            await gw.post("/charges", json=charge())
    assert "chg_1" in state.charges  # the money moved although the reply never came
    assert (await gw.post("/charges", json=charge())).status_code == 200


async def test_validation_and_reset(gw):
    assert (await gw.post("/charges", json=charge(ref="bad ref"))).status_code == 422
    assert (await gw.post("/charges", json=charge(amount="-1"))).status_code == 422
    await gw.post("/charges", json=charge())
    assert (await gw.post("/_reset")).status_code == 204
    assert (await gw.get("/_stats")).json()["charges"] == 0
    assert (await gw.get("/health")).json() == {"status": "ok"}
