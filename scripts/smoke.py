"""End-to-end smoke test against the running compose stack, through nginx.

    python scripts/smoke.py [BASE_URL]          (default http://localhost:8080)

Standard library only, so it runs on any machine and in CI. Walks the main user journey:
login -> search -> seat map -> hold -> pay -> retried pay (same Idempotency-Key)
-> notification delivered by the outbox relay. Exits non-zero on the first failure.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080").rstrip("/")
API = f"{BASE}/api"


def call(method: str, path: str, body=None, token=None, headers=None):
    req = urllib.request.Request(f"{API}{path}", method=method,
                                 data=None if body is None else json.dumps(body).encode())
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"null"), dict(resp.headers)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null"), dict(e.headers)


def check(cond: bool, what: str) -> None:
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        sys.exit(1)


def main() -> None:
    code, body, _ = call("POST", "/auth/login",
                         {"email": "user1@example.com", "password": "User123!"})
    check(code == 200, "login as seeded user1")
    token = body["access_token"]

    day = (dt.date.today() + dt.timedelta(days=3)).isoformat()
    code, found, _ = call("GET", f"/trips?from=Almaty&to=Astana&date={day}")
    check(code == 200 and found["total"] > 0, f"search Almaty -> Astana on {day}")
    trip = found["items"][0]

    code, seat_map, _ = call("GET", f"/trips/{trip['trip_id']}/seats?"
                                    f"from={trip['from_station_id']}&to={trip['to_station_id']}")
    free = [s for s in seat_map["seats"] if s["available"]] if code == 200 else []
    check(bool(free), f"seat map of trip {trip['trip_id']} has free seats")

    hold = {"trip_id": trip["trip_id"], "from_station_id": trip["from_station_id"],
            "to_station_id": trip["to_station_id"],
            "seats": [{"seat_id": free[-1]["seat_id"], "passenger_name": "Smoke Test"}]}
    code, booking, _ = call("POST", "/bookings", hold, token,
                            {"Idempotency-Key": str(uuid.uuid4())})
    check(code == 201 and booking["status"] == "HELD", f"hold seat -> booking {booking.get('id')}")

    key = str(uuid.uuid4())
    path = f"/bookings/{booking['id']}/payment"
    code, paid, headers = call("POST", path, {"payment_method": "tok_visa"}, token,
                               {"Idempotency-Key": key})
    check(code == 200 and paid["booking_status"] == "CONFIRMED",
          f"pay -> CONFIRMED (served by {headers.get('X-Upstream')})")
    code, again, headers = call("POST", path, {"payment_method": "tok_visa"}, token,
                                {"Idempotency-Key": key})
    check(code == 200 and again == paid,
          f"retry with same key replays the same payment (served by {headers.get('X-Upstream')})")

    deadline = time.time() + 15
    subjects: list[str] = []
    while time.time() < deadline:
        _, inbox, _ = call("GET", "/me/notifications", token=token)
        subjects = [n["subject"] for n in inbox["items"]]
        if f"Booking #{booking['id']} confirmed" in subjects:
            break
        time.sleep(0.5)
    check(f"Booking #{booking['id']} confirmed" in subjects, "confirmation notification arrived")
    print("smoke test passed")


if __name__ == "__main__":
    main()
