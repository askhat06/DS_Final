// Shared helpers for the k6 scripts. BASE_URL is the nginx entry point; the API is
// served under /api (see nginx/default.conf).
import http from 'k6/http';

export const BASE = (__ENV.BASE_URL || 'http://localhost:8080').replace(/\/$/, '');
export const API = `${BASE}/api`;
const JSON_HEADERS = { 'Content-Type': 'application/json' };

// Log in the seeded demo users once; every VU reuses the tokens.
export function loginUsers() {
  const tokens = [];
  for (const email of ['user1@example.com', 'user2@example.com', 'user3@example.com']) {
    const res = http.post(`${API}/auth/login`,
      JSON.stringify({ email, password: 'User123!' }), { headers: JSON_HEADERS });
    if (res.status !== 200) throw new Error(`login ${email}: HTTP ${res.status}`);
    tokens.push(res.json('access_token'));
  }
  return tokens;
}

export function authHeaders(token, extra = {}) {
  return { headers: { ...JSON_HEADERS, Authorization: `Bearer ${token}`, ...extra } };
}

export function uuid() {
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    return (c === 'x' ? r : (r & 0x3) | 0x8).toString(16);
  });
}

export function dayFromToday(offset) {
  const d = new Date(Date.now() + offset * 86400000);
  return d.toISOString().slice(0, 10);
}

export const rnd = (a, b) => a + Math.floor(Math.random() * (b - a + 1));
export const pick = (xs) => xs[Math.floor(Math.random() * xs.length)];

// City pairs that exist in the seed (routes ALA-AST and ALA-SHY).
export const CITY_PAIRS = [
  ['Almaty', 'Astana'], ['Almaty', 'Karaganda'], ['Almaty', 'Balkhash'],
  ['Balkhash', 'Astana'], ['Karaganda', 'Astana'], ['Almaty', 'Shymkent'],
  ['Almaty', 'Taraz'], ['Taraz', 'Shymkent'],
];

// 409 (seat taken for an overlapping segment) is a normal business answer, not a
// failure: count only 2xx and 409 as expected for http_req_failed.
export const ACCEPT_409 = http.expectedStatuses({ min: 200, max: 299 }, 409);

// POST with one client-side retry on a lost/failed reply, reusing the same
// Idempotency-Key: exactly what the API contract asks clients to do.
export function postWithRetry(url, body, token, key) {
  const params = { ...authHeaders(token, { 'Idempotency-Key': key }),
                   responseCallback: ACCEPT_409 };
  let res = http.post(url, body, params);
  if (res.status === 0 || res.status === 502 || res.status === 503 || res.status === 504) {
    res = http.post(url, body, params);
  }
  return res;
}
