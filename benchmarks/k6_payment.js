// Booking + payment flow under load (FR-6 + FR-7): hold one seat, then pay for it with an
// Idempotency-Key. Target from NFR-4: p95 < 400 ms at 20 RPS of writes.
//   docker run --rm --network bus-ticketing_default -v "$PWD/benchmarks:/b" grafana/k6 \
//     run -e BASE_URL=http://nginx /b/k6_payment.js --summary-export /b/results/payment.json
// 409 on the hold (seat already taken for an overlapping segment) is a valid outcome.
import http from 'k6/http';
import { check } from 'k6';
import { Counter, Trend } from 'k6/metrics';
import { API, authHeaders, dayFromToday, loginUsers, pick, postWithRetry, rnd, uuid,
         CITY_PAIRS } from './lib.js';

const holdTime = new Trend('hold_duration', true);
const payTime = new Trend('payment_duration', true);
const paid = new Counter('bookings_paid');

export const options = {
  scenarios: {
    pay: { executor: 'constant-arrival-rate', rate: 10, timeUnit: '1s',
           duration: '60s', preAllocatedVUs: 30, maxVUs: 100 },
  },
  thresholds: {
    hold_duration: ['p(95)<400'],
    payment_duration: ['p(95)<400'],
    checks: ['rate>0.99'],
  },
};

export function setup() {
  return { tokens: loginUsers() };
}

export default function (data) {
  const token = pick(data.tokens);
  const [from, to] = pick(CITY_PAIRS);
  const search = http.get(`${API}/trips?from=${from}&to=${to}&date=${dayFromToday(rnd(1, 7))}`,
                          { tags: { name: 'GET /trips' } });
  const items = search.status === 200 ? search.json('items') : [];
  if (!items || items.length === 0) return;
  const trip = pick(items);

  const seats = http.get(`${API}/trips/${trip.trip_id}/seats?from=${trip.from_station_id}` +
                         `&to=${trip.to_station_id}`, { tags: { name: 'GET /trips/{id}/seats' } });
  const free = seats.status === 200 ? seats.json('seats').filter((s) => s.available) : [];
  if (free.length === 0) return;

  const hold = postWithRetry(`${API}/bookings`, JSON.stringify({
    trip_id: trip.trip_id, from_station_id: trip.from_station_id,
    to_station_id: trip.to_station_id,
    seats: [{ seat_id: pick(free).seat_id, passenger_name: 'Load Test' }],
  }), token, uuid());
  holdTime.add(hold.timings.duration);
  check(hold, { 'hold 201/409': (r) => r.status === 201 || r.status === 409 });
  if (hold.status !== 201) return;

  const pay = postWithRetry(`${API}/bookings/${hold.json('id')}/payment`,
                            JSON.stringify({ payment_method: 'tok_visa' }), token, uuid());
  payTime.add(pay.timings.duration);
  if (check(pay, { 'payment 200': (r) => r.status === 200 })) paid.add(1);
}
