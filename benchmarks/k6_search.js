// NFR-3: trip search p95 < 150 ms at 100 RPS (PA/EL path: Redis cache-aside, 5 s TTL).
//   docker run --rm --network bus-ticketing_default -v "$PWD/benchmarks:/b" grafana/k6 \
//     run -e BASE_URL=http://nginx /b/k6_search.js --summary-export /b/results/search.json
import http from 'k6/http';
import { check } from 'k6';
import { API, CITY_PAIRS, dayFromToday, pick, rnd } from './lib.js';

export const options = {
  scenarios: {
    search: { executor: 'constant-arrival-rate', rate: 100, timeUnit: '1s',
              duration: '60s', preAllocatedVUs: 50, maxVUs: 200 },
  },
  thresholds: {
    http_req_duration: ['p(95)<150'],
    http_req_failed: ['rate<0.01'],
  },
};

export default function () {
  const [from, to] = pick(CITY_PAIRS);
  const res = http.get(`${API}/trips?from=${from}&to=${to}&date=${dayFromToday(rnd(1, 7))}`,
                       { tags: { name: 'GET /trips' } });
  check(res, { 'search 200': (r) => r.status === 200 });
}
