// NFR-4: booking p95 < 400 ms at 20 RPS.  Run against the seeded stack (through nginx):
//   k6 run -e BASE_URL=http://localhost:8080 -e JWT_SECRET=dev-secret-change-me \
//          benchmarks/k6_booking.js --summary-export benchmarks/results/booking.json
// 201 (hold created) and 409 (seat already taken) are both valid business outcomes.
import http from 'k6/http';
import crypto from 'k6/crypto';
import encoding from 'k6/encoding';
import { check } from 'k6';
import { Trend } from 'k6/metrics';

const BASE = __ENV.BASE_URL || 'http://localhost:8080';
const SECRET = __ENV.JWT_SECRET || 'dev-secret-change-me';
const holdTime = new Trend('hold_duration', true);

export const options = {
  scenarios: {
    holds: { executor: 'constant-arrival-rate', rate: 20, timeUnit: '1s',
             duration: '60s', preAllocatedVUs: 40, maxVUs: 100 },
  },
  thresholds: {
    'hold_duration': ['p(95)<400'],
    'checks': ['rate>0.99'],        // no 5xx / unexpected codes
  },
};

function jwt(sub, role) {
  const b64 = (o) => encoding.b64encode(JSON.stringify(o), 'rawurl');
  const head = b64({ alg: 'HS256', typ: 'JWT' });
  const body = b64({ sub: String(sub), role, exp: Math.floor(Date.now() / 1000) + 3600 });
  const sig = crypto.hmac('sha256', SECRET, `${head}.${body}`, 'base64rawurl');
  return `${head}.${body}.${sig}`;
}

const rnd = (a, b) => a + Math.floor(Math.random() * (b - a + 1));
// Seed layout: route 1 trips 1..14 (bus 1, seats 1..45), 15..21 (bus 2, seats 46..90);
// route 1 stations: Almaty=1, Balkhash=2, Karaganda=3, Astana=4
export default function () {
  const trip = rnd(1, 21);
  const seatBase = trip <= 14 ? 0 : 45;
  const from = rnd(1, 3);
  const to = rnd(from + 1, 4);
  const payload = JSON.stringify({
    trip_id: trip, from_station_id: from, to_station_id: to,
    seats: [{ seat_id: seatBase + rnd(1, 45), passenger_name: 'Load Test' }],
  });
  const res = http.post(`${BASE}/bookings`, payload, {
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${jwt(rnd(2, 4), 'USER')}`,   // seeded users 2..4 (admin is id 1)
      'Idempotency-Key': `${__VU}-${__ITER}-${Date.now()}`,
    },
  });
  holdTime.add(res.timings.duration);
  check(res, { 'status is 201 or 409': (r) => r.status === 201 || r.status === 409 });
}