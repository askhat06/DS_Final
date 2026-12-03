// NFR-5: error rate < 1 % while one of the three API replicas is killed under load.
// Run together with scripts/chaos_kill_replica.sh (it kills app2 at ~20 s, restarts it
// at ~40 s). Reads go through nginx failover; writes are retried once by the client with
// the same Idempotency-Key, as the API contract says.
import http from 'k6/http';
import { check } from 'k6';
import { API, CITY_PAIRS, dayFromToday, loginUsers, pick, postWithRetry, rnd,
         uuid } from './lib.js';

export const options = {
  scenarios: {
    reads: { executor: 'constant-arrival-rate', rate: 40, timeUnit: '1s', duration: '60s',
             preAllocatedVUs: 40, maxVUs: 150, exec: 'reads' },
    writes: { executor: 'constant-arrival-rate', rate: 5, timeUnit: '1s', duration: '60s',
              preAllocatedVUs: 10, maxVUs: 50, exec: 'writes' },
  },
  thresholds: {
    http_req_failed: ['rate<0.01'],
    checks: ['rate>0.99'],
  },
};

export function setup() {
  return { tokens: loginUsers() };
}

export function reads() {
  const [from, to] = pick(CITY_PAIRS);
  const res = http.get(`${API}/trips?from=${from}&to=${to}&date=${dayFromToday(rnd(1, 7))}`,
                       { tags: { name: 'GET /trips' } });
  check(res, { 'read ok': (r) => r.status === 200 });
}

export function writes(data) {
  const token = pick(data.tokens);
  const trip = rnd(1, 21);                       // route ALA-AST trips (bus 1 and 2)
  const seat = (trip <= 14 ? 0 : 45) + rnd(1, 45);
  const from = rnd(1, 3);
  const res = postWithRetry(`${API}/bookings`, JSON.stringify({
    trip_id: trip, from_station_id: from, to_station_id: rnd(from + 1, 4),
    seats: [{ seat_id: seat, passenger_name: 'Failover Test' }],
  }), token, uuid());
  check(res, { 'write 201/409': (r) => r.status === 201 || r.status === 409 });
}
