import datetime as dt
from decimal import Decimal

import pytest

from app.booking import domain

NOW = dt.datetime(2026, 12, 10, 12, 0, tzinfo=dt.timezone.utc)


def dep(**kw):
    return NOW + dt.timedelta(**kw)


@pytest.mark.parametrize("delta,expected", [
    (dict(days=3), 100),
    (dict(hours=24, seconds=1), 100),
    (dict(hours=24), 50),        # exactly 24h falls in the 2-24h band
    (dict(hours=10), 50),
    (dict(hours=2), 50),         # exactly 2h still 50%
    (dict(hours=1, minutes=59), 0),
    (dict(minutes=1), 0),
    (dict(seconds=0), None),     # departure moment: too late
    (dict(hours=-1), None),
])
def test_refund_percent(delta, expected):
    assert domain.refund_percent(dep(**delta), NOW) == expected


def test_refund_amount_rounding():
    assert domain.refund_amount(Decimal("8000"), 50) == Decimal("4000.00")
    assert domain.refund_amount(Decimal("333.33"), 50) == Decimal("166.67")
    assert domain.refund_amount(Decimal("8000"), 0) == Decimal("0.00")


@pytest.mark.parametrize("a,b,expected", [
    ((0, 2), (0, 2), True), ((0, 1), (1, 2), False), ((1, 2), (0, 1), False),
    ((0, 3), (1, 2), True), ((0, 2), (1, 3), True), ((2, 3), (0, 2), False),
])
def test_segments_overlap(a, b, expected):
    assert domain.segments_overlap(*a, *b) is expected
    assert domain.segments_overlap(*b, *a) is expected  # symmetric


def test_compute_price():
    assert domain.compute_price([Decimal("5000"), Decimal("3000.5")]) == Decimal("8000.50")
    assert domain.compute_price([]) == Decimal("0.00")
