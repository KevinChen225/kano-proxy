// k6 load against the demo model group: ramps to 8 concurrent requests, holds, then ramps
// down. The 3 CLI providers carry 12 in flight (4 each), so 4 stay free for the chat page
// during the demo; 8 still keep both Ollama pods busy (one per worker, one request at a time
// each, the rest queued). Short
// answers keep each request cheap in CPU time. Local model only.
import http from 'k6/http';
import { check, sleep } from 'k6';

const url = 'http://api:8787/g/demo/openai/v1/chat/completions';
const model = 'chat';
const key = __ENV.KANO_API_KEY;

export const options = {
  scenarios: {
    ramp: {
      executor: 'ramping-vus',
      startVUs: 2,
      stages: [
        { duration: '30s', target: 4 },
        { duration: '30s', target: 8 },
        { duration: '3m', target: 8 },
        { duration: '30s', target: 0 },
      ],
      gracefulRampDown: '30s',
    },
  },
  // A failed check alone does not change k6's exit code: without this, a run where every
  // request got 401 still ended the Job as Complete. Past 1 % non-200 the run exits 99 and the
  // Job is Failed (backoffLimit 0, no retry). 1 %, not 0: a chat question sent on top of the
  // load can take a lane slot and leave one request a 503.
  thresholds: {
    checks: ['rate>0.99'],
  },
};

const prompts = [
  'Write a haiku about containers.',
  'Explain what a Kubernetes pod is in two sentences.',
  'Give three tips for writing clean code.',
  'Describe autoscaling to a five-year-old.',
];

// A new pod can start before the network policy admits its address (the first connections
// are refused for about a second): wait for the API before the load starts.
export function setup() {
  const health = url.replace(/\/g\/.*$/, '/health');
  for (let i = 0; i < 60; i++) {
    const res = http.get(health, { timeout: '2s' });
    if (res.status === 200) return;
    sleep(1);
  }
  throw new Error(`API not reachable at ${health}`);
}

export default function () {
  const body = JSON.stringify({
    model,
    max_tokens: 64,
    messages: [{ role: 'user', content: prompts[Math.floor(Math.random() * prompts.length)] }],
  });
  const res = http.post(url, body, {
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${key}` },
    timeout: '180s',
  });
  check(res, { 'status 200': (r) => r.status === 200 });
}
