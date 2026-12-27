// Opt-in preload (keynote2_split.py --sdk-inflight): counts calls the SDK has sent and not yet
// settled (OrderedDispatch.inFlight, below every client queue). Over the measured window it
// writes to `${SB_OUT}.inflight.json` the time-weighted mean and maximum summed over the
// process's Clients (aggregate) and the largest count any one Client reached (client_peak).
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const { OrderedDispatch } = await import(pathToFileURL(join(process.env.HIRSEL_SDK, 'client/ordered.js')).href);
const gate = process.env.SB_SPLIT_GATE, seconds = Number(process.env.SB_SECONDS) * 1000;
let total = 0, start = Infinity, end = Infinity, last = 0, area = 0, max = 0, peak = 0, sends = 0;

function change(delta, client) {
  const now = performance.now();
  const inside = now > start && now < end;
  if (now > start) {
    const from = Math.max(last, start), to = Math.min(now, end);
    if (to > from) area += total * (to - from);
  }
  last = now;
  total += delta;
  if (inside) {
    if (delta > 0) sends += delta;
    if (total > max) max = total;
    if (client > peak) peak = client;
  }
}

for (const name of ['putSend', 'forgetSend', 'close']) {
  const original = OrderedDispatch.prototype[name];
  OrderedDispatch.prototype[name] = function (...args) {
    const before = this.inFlight;
    const result = original.apply(this, args);
    const after = this.inFlight;
    if (after !== before) change(after - before, after);
    return result;
  };
}

const poll = setInterval(() => {
  if (!gate || !existsSync(gate)) return;
  start = Number(readFileSync(gate, 'utf8')) - Date.now() + performance.now();
  end = start + seconds;
  clearInterval(poll);
}, 50);
poll.unref();

process.once('exit', () => {
  if (!process.env.SB_OUT || !Number.isFinite(start)) return;
  change(0, 0);
  const window = Math.min(last, end) - start;
  writeFileSync(`${process.env.SB_OUT}.inflight.json`, JSON.stringify({
    aggregate_mean: window > 0 ? area / window : null, aggregate_max: max, client_peak: peak,
    sends, window_ms: window,
  }) + '\n');
});
