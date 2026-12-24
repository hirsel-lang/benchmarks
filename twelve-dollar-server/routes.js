// One route at a time from 64 clients that never pause.
import http from 'k6/http';

export const options = {
  vus: 64,
  duration: __ENV.DURATION,
  thresholds: { http_req_failed: ['rate==0'] },
  summaryTrendStats: ['med', 'p(95)', 'p(99)', 'max'],
};

const [method, path] = __ENV.ROUTE.split(' ');
const { token } = JSON.parse(open('./target/challenge/seed/tokens.json'))[0];
const params = { headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' } };
const body = path === '/posts' ? '{"body":"hello from a load check"}' : null;

export default function () {
  const id = 1 + Math.floor(Math.random() * 500000);
  http.request(method, __ENV.BASE_URL + path.replace(':id', id), body, params);
}
