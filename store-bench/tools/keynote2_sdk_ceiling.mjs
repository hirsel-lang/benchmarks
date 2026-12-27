// Exercise the emitted keynote2 SDK and its generated null_transfer binding in one process.
// Capture one real reply first, then replay its payload with an in-process Wire peer.
import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { randomBytes } from 'node:crypto';
import { performance } from 'node:perf_hooks';

const [sdkPath, fixturePath, depthOrUrl, secondsArg, warmupArg, tree] = process.argv.slice(2);
const sdk = pathToFileURL(resolve(sdkPath) + '/');
const { Client } = await import(new URL('client/live.js', sdk));
const { MemoryStorage } = await import(new URL('client/memory.js', sdk));
const { Frame } = await import(new URL('client/protocol/frame.js', sdk));
const { bind, identity, kind, want } = await import(new URL('main/entries.js', sdk));
const argumentsFor = n => ({ from_id: n % 100_000, to_id: (n + 1) % 100_000, amount: 1n });

async function open(url, socket, credential = randomBytes(16)) {
  const client = await Client.open({ url, wants: want, kinds: kind, identity,
    storage: new MemoryStorage(), credential: async () => credential, socket });
  await client.whenReady();
  return { client, call: bind(client).call.modules.main.entries.null_transfer };
}

function checkReply(reply) {
  assert.equal(reply.tag, 'Returned');
  assert.equal(reply.value.tag, 'Ok');
}

async function capture(url) {
  let slot, bytes;
  const socket = (endpoint, protocols) => {
    const ws = new WebSocket(endpoint, protocols);
    ws.binaryType = 'arraybuffer';
    const send = ws.send.bind(ws);
    ws.send = data => {
      const frame = Frame.decode(data);
      if (frame.tag === 'Call') {
        const [calls] = frame.values;
        const call = calls.find(item => item.tag === 'StreamStart');
        if (call) slot = call.values[1].slot;
      }
      send(data);
    };
    ws.addEventListener('message', ({ data }) => {
      const frame = Frame.decode(new Uint8Array(data));
      if (frame.tag !== 'Batch') return;
      for (const { outcome } of [...frame.values[4], ...frame.values[5]]) {
        if (outcome.tag === 'Returned') bytes = Buffer.from(outcome.value).toString('hex');
      }
    });
    return ws;
  };
  const { client, call } = await open(url, socket);
  try {
    checkReply(await call(argumentsFor(0)));
    assert.ok(Number.isInteger(slot) && typeof bytes === 'string',
      `null reply capture incomplete (slot=${slot}, bytes=${bytes?.length ?? 0})`);
    writeFileSync(fixturePath, JSON.stringify({ slot, bytes }) + '\n', { flag: 'wx' });
  } finally {
    await client.close();
  }
}

async function micro(depth, seconds, warmup) {
  assert.ok([1, 40].includes(depth) && seconds > 0 && warmup >= 0 && tree);
  const hdr = createRequire(join(resolve(tree), 'package.json'))('hdr-histogram-js');
  const { slot, bytes } = JSON.parse(readFileSync(fixturePath));
  const payload = new Uint8Array(Buffer.from(bytes, 'hex'));
  let replied = 0;

  function peerFor(subject) {
    return () => {
      const grant = { calls: 0n, byte_count: 0n, share_calls: depth, share_bytes: 262144n };
      const emit = frame => {
        const data = Frame.encode(frame);
        queueMicrotask(() => peer.onmessage({ data }));
      };
      const peer = {
        bufferedAmount: 0,
        close() {},
        send(data) {
          const frame = Frame.decode(data);
          switch (frame.tag) {
            case 'Hello':
              emit({ tag: 'Welcome', values: [{ issuer: 2, subject }, 1n, grant, 262144,
                262144n, identity.digest, identity.target, identity.n_place, 14000000n,
                5184000000n, { hi: 0n, lo: 0n }, 0,
                { item_bytes: 262144, positions: 64, retained_bytes: 262144n }] });
              for (let i = 0; i < want.length; ++i) emit({ tag: 'Placed', value: { tag: 'Ready', value: i } });
              break;
            case 'Window': {
              const [epoch, demand, spent, used] = frame.values;
              const calls = spent + BigInt(demand.calls), size = used + demand.byte_count;
              if (calls > grant.calls || size > grant.byte_count) {
                if (calls > grant.calls) grant.calls = calls;
                if (size > grant.byte_count) grant.byte_count = size;
                emit({ tag: 'Credit', values: [epoch, grant] });
              }
              break;
            }
            case 'Ping':
              emit({ tag: 'Pong', value: frame.value });
              break;
            case 'Call': {
              const [calls, settled] = frame.values;
              assert.equal(settled.length, 0);
              const done = calls.map(call => {
                assert.equal(call.tag, 'StreamStart');
                const [, item] = call.values;
                assert.equal(item.slot, slot);
                ++replied;
                return { stream: item.stream, p: item.p, outcome: { tag: 'Returned', value: payload } };
              });
              emit({ tag: 'Batch', values: [1n, { tag: 'Holder' }, 0n, [], done, [], []] });
              break;
            }
            default:
              throw Error(`unexpected SDK frame ${frame.tag}`);
          }
        },
      };
      queueMicrotask(() => peer.onopen());
      return peer;
    };
  }

  const workers = [];
  try {
    for (let i = 0; i < 32; ++i) {
      const identity = randomBytes(16);
      workers.push(await open('ws://loopback', peerFor(identity), identity));
    }
    async function cohort(duration, hist) {
      const start = performance.now(), end = start + duration * 1000;
      const before = process.cpuUsage(), repliedBefore = replied;
      let issued = 0, samples = 0;
      async function worker(call) {
        while (performance.now() < end) {
          const prior = performance.now();
          checkReply(await call(argumentsFor(issued++)));
          const now = performance.now();
          if (now < end) {
            ++samples;
            hist?.recordValue(Math.max(1, Math.round((now - prior) * 1000)));
          }
        }
      }
      await Promise.all(workers.flatMap(({ call }) => Array.from({ length: depth }, () => worker(call))));
      assert.equal(replied - repliedBefore, issued);
      const used = process.cpuUsage(before), wall = performance.now() - start;
      return { samples, calls_per_second: samples / duration,
        cpu_us_per_call: (used.user + used.system) / issued,
        driver_cpu_percent: (used.user + used.system) / wall / 10,
        tail: issued - samples };
    }
    await cohort(warmup);
    const hist = hdr.build({ lowestDiscernibleValue: 1, highestTrackableValue: 10_000_000_000,
      numberOfSignificantValueDigits: 3 });
    const row = await cohort(seconds, hist);
    assert.ok(row.samples > 0);
    console.log(JSON.stringify({ arm: 'micro', depth, processes: 1, clients: 32, seconds, warmup,
      ...row, p50_ms: hist.getValueAtPercentile(50) / 1000,
      p99_ms: hist.getValueAtPercentile(99) / 1000 }));
  } finally {
    await Promise.all(workers.map(({ client }) => client.close()));
  }
}

if (depthOrUrl?.startsWith('ws://')) await capture(depthOrUrl);
else await micro(Number(depthOrUrl), Number(secondsArg), Number(warmupArg), tree);
