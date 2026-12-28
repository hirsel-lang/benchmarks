// Execute one churn plan against one platform (actor-churn/METHOD.md §2–§3).
//
//   node loadgen.mjs --plan plan.jsonl --platform hirsel|workerd|rivet --target URL \
//        --run-id ID --out DIR [--shard I/N] [--start-at EPOCH_MS]
//
// Sends every planned write at its planned time on the actor's session, never waiting for
// earlier acknowledgements. Writes DIR/writes.jsonl ([actor, k, sent_ms, ack_ms, error], ms
// from run start), DIR/opens.jsonl ([actor, attempt, start_ms, end_ms, error]), and
// DIR/lag.json (timer lag sampled every 10 ms over the hold). Run start is
// --start-at (Unix ms, so bench.py's samplers and every shard share it) or 2 s after init.
import { createHash } from "node:crypto";
import { readFileSync, writeFileSync, createWriteStream } from "node:fs";
import { performance } from "node:perf_hooks";
import { parseArgs } from "node:util";

const { values: opt } = parseArgs({
  options: {
    plan: { type: "string" }, platform: { type: "string" }, target: { type: "string" },
    "run-id": { type: "string" }, out: { type: "string" }, shard: { type: "string", default: "0/1" },
    "start-at": { type: "string" },
  },
});
const adapter = (await import(`./${opt.platform}.mjs`)).default;
const [shard, shards] = opt.shard.split("/").map(Number);
const lines = readFileSync(opt.plan, "utf8").trim().split("\n");
const header = JSON.parse(lines[0]);
const w = header.workload;
const actors = lines.slice(1).map((l) => JSON.parse(l)).filter((a) => a[0] % shards === shard);
const end = w.ramp_ms + w.settle_ms + w.hold_ms;
const holdStart = w.ramp_ms + w.settle_ms;
const GRACE_MS = 5000;
const OPEN_RETRIES = 5;
const opens = [];
const socketEvents = [];
const admissions = [];
const retirements = [];
const OPEN_BACKOFF_MS = 100;

const value = (actor, k) =>
  createHash("sha256").update(`${w.seed}:${actor}:${k}`).digest("hex");

const results = [];
const client = await adapter.init({
  target: opt.target,
  runId: opt["run-id"],
  recordAdmission: (actor) => admissions.push([now(), actor]),
  recordSocket: (actor, socket, event, detail) => socketEvents.push([now(), actor, socket, event, detail]),
});
const t0 = opt["start-at"]
  ? performance.now() + (Number(opt["start-at"]) - Date.now())
  : performance.now() + 2000; // let every timer arm before the plan starts
const now = () => performance.now() - t0;

// One event heap for every start, write and retirement: [t, seq, fn].
const heap = [];
let seq = 0;
const push = (t, fn) => {
  heap.push([t, seq++, fn]);
  let i = heap.length - 1;
  while (i > 0) {
    const p = (i - 1) >> 1;
    if (heap[p][0] < heap[i][0] || (heap[p][0] === heap[i][0] && heap[p][1] < heap[i][1])) break;
    [heap[p], heap[i]] = [heap[i], heap[p]];
    i = p;
  }
};
const pop = () => {
  const top = heap[0];
  const last = heap.pop();
  if (heap.length) {
    heap[0] = last;
    let i = 0;
    for (;;) {
      const l = 2 * i + 1, r = l + 1;
      let m = i;
      const lt = (a, b) => heap[a][0] < heap[b][0] || (heap[a][0] === heap[b][0] && heap[a][1] < heap[b][1]);
      if (l < heap.length && lt(l, m)) m = l;
      if (r < heap.length && lt(r, m)) m = r;
      if (m === i) break;
      [heap[m], heap[i]] = [heap[i], heap[m]];
      i = m;
    }
  }
  return top;
};

function send(st, k, row) {
  const rec = [st.actor, k, now(), null, null];
  results.push(rec);
  adapter.write(st.session, row, value(st.actor, k)).then(
    () => { rec[3] = now(); },
    (e) => { rec[4] = String(e?.message ?? e).slice(0, 200); },
  );
}

async function open(st) {
  for (let attempt = 0; attempt <= OPEN_RETRIES && !st.retired; attempt++) {
    const record = [st.actor, attempt + 1, now(), null, null];
    opens.push(record);
    try {
      st.session = await adapter.open(client, `${opt["run-id"]}-${st.actor}`);
      record[3] = now();
      if (st.retired) { adapter.retire(st.session).catch(() => {}); return; }
      for (const [k, row] of st.queued.splice(0)) send(st, k, row);
      return;
    } catch (e) {
      record[3] = now();
      record[4] = String(e?.message ?? e).slice(0, 200);
      await new Promise((r) => setTimeout(r, OPEN_BACKOFF_MS * 2 ** attempt));
    }
  }
}

for (const [actor, _slot, start, writes] of actors) {
  const st = { actor, session: null, queued: [], retired: false };
  push(start, () => { open(st); });
  writes.forEach(([t, row], k) => push(t, () => {
    if (st.session) send(st, k, row); else st.queued.push([k, row]);
  }));
  push(start + w.lifetime_ms, () => {
    st.retired = true;
    if (!st.session) return;
    const record = [actor, now(), null, null];
    retirements.push(record);
    adapter.retire(st.session).then(
      () => { record[2] = now(); },
      (e) => { record[3] = String(e?.message ?? e).slice(0, 200); },
    );
  });
}

// Timer lag: how late a 10 ms interval fires, sampled over the hold.
const lag = [];
let expect = null;
const lagTimer = setInterval(() => {
  const t = now();
  if (expect !== null && t >= holdStart && t < end) lag.push(Math.max(0, t - expect));
  expect = t + 10;
}, 10);

await new Promise((resolve) => {
  const tick = () => {
    const t = now();
    while (heap.length && heap[0][0] <= t) pop()[2]();
    if (!heap.length) return resolve();
    setTimeout(tick, Math.max(0, heap[0][0] - now()));
  };
  setTimeout(tick, Math.max(0, -now()));
});
await new Promise((r) => setTimeout(r, Math.max(0, end + GRACE_MS - now())));
clearInterval(lagTimer);

const suffix = shards > 1 ? `.${shard}` : "";
const out = createWriteStream(`${opt.out}/writes${suffix}.jsonl`);
for (const r of results) out.write(JSON.stringify(r.map((x) => (typeof x === "number" ? Math.round(x * 1000) / 1000 : x))) + "\n");
await new Promise((r) => out.end(r));
writeFileSync(`${opt.out}/opens${suffix}.jsonl`,
  opens.map((r) => JSON.stringify(r)).join("\n") + "\n");
if (admissions.length) {
  writeFileSync(`${opt.out}/admissions${suffix}.jsonl`,
    admissions.map((r) => JSON.stringify(r)).join("\n") + "\n");
}
if (socketEvents.length) {
  writeFileSync(`${opt.out}/sockets${suffix}.jsonl`,
    socketEvents.map((r) => JSON.stringify(r)).join("\n") + "\n");
}
writeFileSync(`${opt.out}/lag${shards > 1 ? `.${shard}` : ""}.json`, JSON.stringify({ samples_ms: lag.map((x) => Math.round(x * 1000) / 1000) }));
writeFileSync(`${opt.out}/retirements${shards > 1 ? `.${shard}` : ""}.json`, JSON.stringify(retirements));
await adapter.close?.(client);
process.exit(0);
