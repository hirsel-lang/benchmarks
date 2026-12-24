// The challenge's load script, unmodified, with k6 told to report each route and status.
import run, { options as challenge } from './target/challenge/bench/load.js';

const thresholds = { ...challenge.thresholds };
for (const route of ['GET /feed', 'GET /posts/:id', 'POST /posts/:id/like', 'POST /posts']) {
  thresholds[`http_req_duration{name:${route}}`] = ['max>=0'];
}
for (const status of [0, 200, 201, 500, 503]) {
  thresholds[`http_reqs{status:${status}}`] = ['count>=0'];
}

export const options = { ...challenge, thresholds };
export default run;
