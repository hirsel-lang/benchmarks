import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { readFile, writeFile } from 'node:fs/promises';
import { Socket } from 'node:net';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import hdr from 'hdr-histogram-js';
import { WebSocketServer } from 'ws';
import { Client } from '@hirsel/client';
import { CloningMemoryStorage } from './connectors/hirsel.ts';
import { NodeStorage } from '@hirsel/client/node';
import { checkExchange, inProcessSocket, nullSession, recordedBytes } from './null-peer.mjs';
import { measureAllocations, saveProfiles, startCpuProfile } from './profile.mjs';
import { pickTwoDistinct, zipfSampler } from './core/zipf.ts';

const [mode, configPath] = process.argv.slice(2);
const cfg = JSON.parse(await readFile(configPath, 'utf8'));
const entries = await import(pathToFileURL(join(cfg.bindings, 'entries.js')).href);
const codecs = await import(pathToFileURL(join(cfg.bindings, 'codec.js')).href);
const rt = { ...entries, ...codecs, transferOk: codecs.Result0.encode({ tag: 'Ok', value: undefined }) };
const json = x => JSON.stringify(x, (_, v) => typeof v === 'bigint' ? v.toString() : v);
const output = value => console.log(json(value));

const initial = 1_000_000_000n;
const processCpu = pid => {
  if (!pid) return 0;
  const stat = readFileSync(`/proc/${pid}/stat`, 'utf8');
  const fields = stat.slice(stat.lastIndexOf(') ') + 2).split(' ');
  return (Number(fields[11]) + Number(fields[12])) / cfg.clock_ticks;
};
const seconds = ({ user, system }) => (user + system) / 1e6;
const histogram = () => hdr.build({ numberOfSignificantValueDigits: 3 });
const percentiles = hist => ({
  p50: hist.getValueAtPercentile(50),
  p90: hist.getValueAtPercentile(90),
  p99: hist.getValueAtPercentile(99),
  p999: hist.getValueAtPercentile(99.9),
  max: hist.maxValue,
});
function unwrap(outcome) {
  if (outcome.tag === 'Returned' && outcome.value?.tag === 'Ok') return outcome.value.value;
  throw new Error(`transfer or control call failed: ${json(outcome)}`);
}

let created = 0;
async function open(url, storage, scope = {}) {
  const credential = randomBytes(16);
  const diagnostics = [];
  const client = await Client.open({
    url, wants: rt.want, kinds: rt.kind, identity: rt.identity, frame: scope.frame ?? rt.Frame,
    credential: async () => credential,
    storage: storage === 'memory' ? new CloningMemoryStorage() :
      new NodeStorage(join(cfg.client_state, `client-${process.pid}-${created++}`)),
    socket: scope.socket,
    onDiagnostic: d => { diagnostics.push(d); console.error(d); },
  });
  let timer;
  try {
    const timeout = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(`SDK did not become ready at ${url}`)), 10_000);
    });
    await Promise.race([client.whenReady(), timeout]);
  } catch (error) {
    await client.close();
    throw error;
  } finally {
    clearTimeout(timer);
  }
  const transport = scope.count ? {
    call(want, args, decode, options) {
      scope.count.args_encoded++;
      return client.call(want, args, bytes => {
        scope.count.results_decoded++;
        return decode(bytes);
      }, options);
    },
  } : client;
  return {
    api: rt.bind(transport).call.main,
    async close() {
      await client.close();
      assert.deepEqual(diagnostics, []);
    },
  };
}

async function oracle(seeding) {
  if (seeding) {
    const { api, close } = await open(cfg.url, 'node');
    try {
      for (let start = 0; start < cfg.accounts; start += 10_000) {
        const count = Math.min(cfg.accounts - start, 10_000);
        assert.equal(unwrap(await api.seed({ start, count, balance: initial })), count);
      }
    } finally { await close(); }
  }
  const { api, close } = await open(cfg.url, 'node');
  try {
    const totals = unwrap(await api.verify(initial));
    assert.equal(BigInt(totals.count), BigInt(cfg.accounts));
    assert.equal(totals.sum, initial * BigInt(cfg.accounts));
    assert(BigInt(totals.min) >= 0n);
    if (seeding) assert.equal(BigInt(totals.changed), 0n);
    else assert(BigInt(totals.changed) > 0n);
    output({ totals });
  } finally { await close(); }
}

async function prepare() {
  assert(rt.kind[0] === 'transact');
  await writeFile(cfg.native_bindings, json({
    identity: { ...rt.identity, digest: [...rt.identity.digest] },
    wants: rt.want.map(want => ({ ...want, identity: [...want.identity],
      recovery: want.recovery.tag === "Some" ? want.recovery.value.tag.toLowerCase() : null })),
    transfer_args: [...rt.Args0.encode({ from_id: 2, to_id: 257, amount: 1n })],
    transfer_ok: [...rt.transferOk],
  }));
  const pick = zipfSampler(cfg.accounts, cfg.alpha);
  const pairs = Buffer.allocUnsafe(cfg.pairs * 8);
  for (let i = 0; i < cfg.pairs; i++) {
    const [from, to] = pickTwoDistinct(pick);
    pairs.writeUInt32LE(from, i * 8);
    pairs.writeUInt32LE(to, i * 8 + 4);
  }
  await writeFile(cfg.pair_file, pairs);
}

async function capture() {
  async function balances() {
    const { api, close } = await open(cfg.url, 'node');
    try {
      const rows = await Promise.all([0, 1, 2].map(id => api.get_account(id)));
      return rows.map(outcome => {
        const value = unwrap(outcome);
        assert.equal(value.tag, 'Some');
        return value.value;
      });
    } finally { await close(); }
  }
  const before = await balances();
  const socket = new WebSocket(cfg.url, 'hirsel.5');
  socket.binaryType = 'arraybuffer';
  const messages = [];
  let resolve, reject;
  let failure;
  socket.onmessage = ({ data }) => {
    const bytes = new Uint8Array(data);
    if (resolve) {
      const deliver = resolve;
      resolve = reject = undefined;
      deliver(bytes);
    } else messages.push(bytes);
  };
  const fail = () => {
    failure = new Error('Place disconnected during exchange capture');
    reject?.(failure);
  };
  socket.onclose = socket.onerror = fail;
  await new Promise((ok, bad) => {
    socket.onopen = ok;
    socket.onerror = () => bad(new Error('opening capture socket failed'));
  });
  socket.onerror = fail;
  assert.equal(socket.protocol, 'hirsel.5');
  const next = async () => {
    if (failure) throw failure;
    if (messages.length) return messages.shift();
    return new Promise((ok, bad) => { resolve = ok; reject = bad; });
  };
  const exchange = [];
  const step = async (frame, length) => {
    const out = rt.Frame.encode(frame);
    socket.send(out);
    const incoming = [];
    for (let i = 0; i < length; i++) incoming.push(await next());
    exchange.push({ out: recordedBytes(out), in: incoming.map(recordedBytes) });
    return incoming;
  };
  try {
    const [welcome] = await step({ tag: 'Hello', values: [
      { tag: 'Some', value: randomBytes(16) }, rt.want,
      {calls: 1, byte_count: 52n, head_bytes: 52},
    ] }, 1 + rt.want.length);
    const hello = rt.Frame.decode(welcome);
    assert.equal(hello.tag, 'Welcome');
    const [ , epoch, initialGrant ] = hello.values;
    const stream = { t: hello.values[8], n: randomBytes(8).readBigUInt64LE() };
    let grant = initialGrant, spentCalls = 0n, spentBytes = 0n;
    const acceptCredit = frame => {
      assert.equal(frame.tag, 'Credit');
      assert.equal(frame.values[0], epoch);
      assert(frame.values[1].calls >= grant.calls && frame.values[1].byte_count >= grant.byte_count);
      grant = frame.values[1];
    };
    // Two positions and a repeat with identical (caller, stream, position, bytes).
    for (const p of [0n, 1n, 1n]) {
      const from_id = p === 0n ? 0 : 1;
      const args = rt.Args0.encode({ from_id, to_id: from_id + 1, amount: 1n });
      const bytes = BigInt(args.length + 36);
      while (grant.calls - spentCalls < 1n || grant.byte_count - spentBytes < bytes) {
        const raw = await next();
        acceptCredit(rt.Frame.decode(raw));
        exchange.at(-1).in.push(recordedBytes(raw));
      }
      spentCalls++;
      spentBytes += bytes;
      const out = rt.Frame.encode({ tag: 'Call', values: [[{ stream, p, slot: 0, deadline_ms: 30_000, arg: args }], []] });
      socket.send(out);
      const frames = [];
      while (true) {
        const raw = await next(), frame = rt.Frame.decode(raw);
        frames.push(recordedBytes(raw));
        if (frame.tag === 'Batch') break;
        acceptCredit(frame);
      }
      exchange.push({out: recordedBytes(out), in: frames});
    }
    const limits = checkExchange(rt, exchange);
    await writeFile(cfg.exchange, json(exchange) + '\n');
    output({ request_messages: exchange.length,
      response_messages: exchange.flatMap(s => s.in).length, limits });
  } finally { socket.close(); }
  const after = await balances();
  assert.deepEqual(after, [before[0] - 1n, before[1], before[2] + 1n],
    'replaying a recorded transfer changed balances');
}

async function checkedLimits() {
  return checkExchange(rt, JSON.parse(await readFile(cfg.exchange, 'utf8')));
}

async function peer() {
  const limits = await checkedLimits();
  const server = new WebSocketServer({
    host: '127.0.0.1', port: 0,
    handleProtocols: protocols => protocols.has('hirsel.5') && 'hirsel.5',
  });
  server.on('connection', socket => {
    assert.equal(socket.protocol, 'hirsel.5');
    socket._socket.setNoDelay(true);
    const receive = nullSession(rt, bytes => socket.send(bytes), limits);
    socket.on('message', (data, binary) => {
      assert(binary);
      receive(data);
    });
  });
  await new Promise((ok, bad) => {
    server.once('listening', ok);
    server.once('error', bad);
  });
  output({ port: server.address().port });
}

function occupancy() {
  let current = 0;
  let peak = 0;
  let peakPerWorker = 0;
  const workers = new Uint32Array(cfg.workers);
  return {
    async call(worker, invoke) {
      current++;
      workers[worker]++;
      peak = Math.max(peak, current);
      peakPerWorker = Math.max(peakPerWorker, workers[worker]);
      try { return await invoke(); }
      finally { current--; workers[worker]--; }
    },
    reset() { assert.equal(current, 0); peak = peakPerWorker = 0; },
    result() {
      return { peak, peak_per_worker: peakPerWorker, configured_per_worker: cfg.depth,
        unit: 'application calls including SDK queue' };
    },
  };
}

function countSdk(socketFactory, url) {
  const names = ['structured_clones', 'args_encoded', 'results_decoded', 'frames_encoded',
    'frames_decoded', 'socket_sends', 'socket_writes'];
  const count = Object.fromEntries(names.map(name => [name, 0]));
  const port = Number(new URL(url).port);
  const clone = globalThis.structuredClone;
  const write = Socket.prototype.write;
  globalThis.structuredClone = function (...args) {
    count.structured_clones++;
    return clone.apply(this, args);
  };
  if (!socketFactory) {
    Socket.prototype.write = function (...args) {
      if (this.remotePort === port) count.socket_writes++;
      return write.apply(this, args);
    };
  }
  return {
    count,
    frame: {
      encode(frame) { count.frames_encoded++; return rt.Frame.encode(frame); },
      decode(bytes) { count.frames_decoded++; return rt.Frame.decode(bytes); },
    },
    socket(url, protocol) {
      const socket = socketFactory?.(url, protocol) ?? new WebSocket(url, protocol);
      const send = socket.send.bind(socket);
      socket.send = bytes => { count.socket_sends++; send(bytes); };
      return socket;
    },
    reset() { for (const name of names) count[name] = 0; },
    restore() { globalThis.structuredClone = clone; Socket.prototype.write = write; },
  };
}

async function bare() {
  const flight = occupancy();
  const inner = mode === 'in-process'
    ? inProcessSocket.bind(null, rt, await checkedLimits()) : undefined;
  const url = cfg.null_url ?? cfg.url;
  const scope = cfg.profile ? countSdk(inner, url) : { socket: inner };
  const clients = [];
  for (let i = 0; i < cfg.workers; i++) clients.push(await open(url, cfg.storage, scope));
  const pairs = await readFile(cfg.pair_file);

  async function window(duration, limit = Infinity) {
    const hist = histogram();
    const end = performance.now() + duration * 1000;
    let drained = 0;
    let launched = 0;
    await Promise.all(clients.map(async ({ api }, worker) => {
      let offset = worker * Math.max(1, Math.floor(cfg.pairs / cfg.workers)) * 8;
      let issued = 0;
      const loop = async () => {
        while (issued < limit && performance.now() < end) {
          const from = pairs.readUInt32LE(offset);
          const to = pairs.readUInt32LE(offset + 4);
          offset = (offset + 8) % pairs.length;
          const at = performance.now();
          issued++;
          launched++;
          const value = await flight.call(worker,
            () => api.transfer({ from_id: from, to_id: to, amount: 1n }));
          unwrap(value);
          const now = performance.now();
          if (now <= end) hist.recordValue(Math.max(1, Math.round((now - at) * 1000)));
          else drained++;
        }
      };
      await Promise.all(Array.from({ length: Math.min(cfg.depth, limit) }, loop));
    }));
    return { hist, launched, drained };
  }

  try {
    if (cfg.warmup) await window(cfg.warmup);
    flight.reset();
    scope.reset?.();
    const stopProfile = cfg.profile ? await startCpuProfile() : undefined;
    const otherPid = mode === 'bare' ? cfg.place_pid : cfg.peer_pid;
    const other0 = processCpu(otherPid);
    const self0 = process.cpuUsage();
    const { hist, launched, drained } = await window(cfg.seconds);
    const self = seconds(process.cpuUsage(self0));
    const calls = hist.totalCount;
    assert(calls > 0);
    const cpu_seconds = { sdk_loop: self };
    if (otherPid) {
      cpu_seconds[mode === 'bare' ? 'place' : 'null_peer'] = processCpu(otherPid) - other0;
    }
    let diagnostics;
    if (stopProfile) {
      const counts_per_call = Object.fromEntries(Object.entries(scope.count).map(([k, v]) => [k, v / launched]));
      const cpu = await stopProfile();
      const allocation = await measureAllocations(() => window(Infinity, Math.max(1, Math.floor(256 / cfg.workers))));
      diagnostics = { counts_per_call, profile: await saveProfiles(cfg.profile, cpu, allocation, launched) };
    }
    output({
      samples: calls, tps: calls / cfg.seconds, latency_us: percentiles(hist),
      calls_in_flight: flight.result(), launched, drained_after_window: drained,
      cpu_seconds,
      calls_per_sdk_core_second: launched / self,
      ...diagnostics,
    });
  } finally {
    scope.restore?.();
    await Promise.all(clients.map(client => client.close()));
  }
}

async function upstream() {
  // The diagnostic checkout applies only boundary callbacks to the published runOne.
  const [{ runOne }, { default: scenario }, { getSharedRuntimeDefaults }, { default: connector }] =
    await Promise.all([
      import('./core/runner.ts'),
      import('./tests/test-1/hirsel.ts'),
      import('./config.ts'),
      import('./connectors/hirsel.ts'),
    ]);
  const mock = { name: 'noop', async open() {}, async close() {}, async call() {} };
  const root = mode === 'noop' ? mock : connector();
  const flight = occupancy();
  root.createWorker = (original => async opts => {
    const worker = original ? await original(opts) : { ...mock };
    const call = worker.call;
    worker.call = (...args) => flight.call(opts.index, () => call(...args));
    return worker;
  })(root.createWorker);
  let client0, place0, cpu_seconds;
  const result = await runOne({
    connector: root,
    scenario: scenario.run,
    seconds: cfg.seconds,
    concurrency: cfg.workers,
    accounts: cfg.accounts,
    alpha: cfg.alpha,
    runtimeConfig: { ...getSharedRuntimeDefaults(), verifyTransactions: false },
    onMeasureStart() {
      flight.reset();
      place0 = processCpu(cfg.place_pid);
      client0 = process.cpuUsage();
    },
    onMeasureEnd() {
      cpu_seconds = { upstream_node: seconds(process.cpuUsage(client0)) };
      if (mode === 'upstream') cpu_seconds.place = processCpu(cfg.place_pid) - place0;
    },
  });
  assert(cpu_seconds && result.samples > 0);
  assert.equal(result.failed, 0, json(result.failures));
  output({
    samples: result.samples, tps: result.tps,
    latency_us: percentiles(hdr.decodeFromCompressedBase64(result.hdr_base64)),
    cpu_seconds, calls_in_flight: flight.result(),
    launched: result.completed_total,
    drained_after_window: result.completed_total - result.samples,
  });
}

switch (mode) {
  case 'prepare': await prepare(); break;
  case 'seed': await oracle(true); break;
  case 'verify': await oracle(false); break;
  case 'capture': await capture(); break;
  case 'peer': await peer(); break;
  case 'in-process': case 'loopback': case 'bare': await bare(); break;
  case 'upstream': case 'noop': await upstream(); break;
  default: throw new Error(`unknown mode ${mode}`);
}
