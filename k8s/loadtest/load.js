import http from 'k6/http';
import { check } from 'k6';

const ORDERS = 'http://order-service:8000';
const INVENTORY = 'http://inventory-service:8000';
const SKU = __ENV.SKU || 'LOAD-SKU';
const PROFILE = __ENV.PROFILE || 'baseline';

// "Arrival rate" = an OPEN model: new visitors keep arriving at the set rate even if
// the system slows down, like real traffic. A fixed group of looping users would
// slow down along with the system and hide the problem.
const profiles = {
  baseline: {
    executor: 'constant-arrival-rate',
    rate: 5, timeUnit: '1s', duration: '3m',
    preAllocatedVUs: 10, maxVUs: 100,
  },
  ramp: {
    executor: 'ramping-arrival-rate',
    startRate: 5, timeUnit: '1s',
    preAllocatedVUs: 20, maxVUs: 300,
    stages: [
      { target: 20, duration: '2m' },
      { target: 40, duration: '2m' },
      { target: 80, duration: '2m' },
      { target: 120, duration: '2m' },
    ],
  },
  spike: {
    executor: 'ramping-arrival-rate',
    startRate: 5, timeUnit: '1s',
    preAllocatedVUs: 20, maxVUs: 300,
    stages: [
      { target: 5, duration: '1m' },
      { target: 80, duration: '10s' },   // the "tickets go on sale" moment
      { target: 80, duration: '3m' },
      { target: 5, duration: '1m' },
    ],
  },
    stress: {
    executor: 'ramping-arrival-rate',
    startRate: 50, timeUnit: '1s',
    preAllocatedVUs: 50, maxVUs: 500,
    stages: [
      { target: 200, duration: '2m' },
      { target: 400, duration: '2m' },
      { target: 600, duration: '2m' },
      { target: 800, duration: '2m' },
    ],
  },
    bigspike: {
    executor: 'ramping-arrival-rate',
    startRate: 5, timeUnit: '1s',
    preAllocatedVUs: 50, maxVUs: 500,
    stages: [
      { target: 5, duration: '1m' },
      { target: 600, duration: '10s' },   // well past one pod's ~130/s limit
      { target: 600, duration: '3m' },
      { target: 5, duration: '1m' },
    ],
  },
};

export const options = {
  scenarios: { load: profiles[PROFILE] },
  // Our SLOs as pass/fail criteria for the whole test
  thresholds: {
    http_req_failed: ['rate<0.005'],
    'http_req_duration{name:create_order}': ['p(95)<500'],
  },
  summaryTrendStats: ['avg', 'p(50)', 'p(95)', 'p(99)', 'max'],
};

export default function () {
  // A realistic mix: every visitor browses, about 30% buy
  const stock = http.get(`${INVENTORY}/stock/${SKU}`, { tags: { name: 'get_stock' } });
  check(stock, { 'stock 200': (r) => r.status === 200 });

  if (Math.random() < 0.3) {
    const res = http.post(
      `${ORDERS}/orders`,
      JSON.stringify({ sku: SKU, quantity: 1 }),
      {
        headers: { 'Content-Type': 'application/json' },
        tags: { name: 'create_order' },
        timeout: '10s',
      },
    );
    check(res, { 'order 201': (r) => r.status === 201 });
  }
}