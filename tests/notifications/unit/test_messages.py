import pytest

from app.notifications.messages import SILENT_EVENTS, render


def test_confirmation():
    m = render("booking.confirmed", {"booking_id": 7, "user_id": 1, "amount": "8000.00"})
    assert m is not None
    assert m.subject == "Booking #7 confirmed" and "8000.00 KZT" in m.body


@pytest.mark.parametrize(("payload", "fragment"), [
    ({"booking_id": 3, "refund_percent": 50, "refund_amount": "4000.00"},
     "refund of 4000.00 KZT (50%)"),
    ({"booking_id": 3, "refund_percent": 0, "refund_amount": "0.00"}, "No refund applies."),
])
def test_passenger_cancellation(payload, fragment):
    m = render("booking.cancelled", payload)
    assert m is not None and m.subject == "Booking #3 cancelled" and fragment in m.body


def test_trip_cancellation_by_operator():
    m = render("booking.cancelled", {"booking_id": 3, "reason": "trip_cancelled", "trip_id": 9,
                                     "refund_percent": 100, "refund_amount": "8000.00"})
    assert m is not None and m.subject == "Trip cancelled: booking #3"
    assert "trip #9" in m.body and "(100%)" in m.body


@pytest.mark.parametrize(("event", "subject"), [
    ("booking.expired", "Hold expired: booking #5"),
    ("payment.failed", "Payment declined: booking #5"),
    ("payment.refunded", "Payment refunded: booking #5"),
])
def test_other_events(event, subject):
    m = render(event, {"booking_id": 5, "amount": "1.00", "reason": "card_declined"})
    assert m is not None and m.subject == subject


def test_silent_and_unknown_events_have_no_message():
    assert "trip.cancelled" in SILENT_EVENTS
    assert render("something.new", {"booking_id": 1}) is None
