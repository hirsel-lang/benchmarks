import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';

export function recordedBytes(bytes) {
  return Buffer.from(bytes).toString('hex');
}

export function nullSession(rt, send, {
  epoch = 1n, frameMax, budget, retention, now = BigInt(Date.now()), versions,
} = {}) {
  let want, grant;
  let spentCalls = 0n, spentBytes = 0n, version = 0n;
  const lanes = new Map();
  const emit = frame => send(rt.Frame.encode(frame));
  const max = frameMax - 12;
  const issue = demand => {
    assert(demand.head_bytes <= demand.byte_count && (demand.calls || !demand.head_bytes));
    if (demand.head_bytes > max) return false;
    want = demand;
    const unusedCalls = grant.calls - spentCalls;
    const unusedBytes = grant.byte_count - spentBytes;
    const neededCalls = BigInt(want.calls);
    grant = {
      calls: grant.calls + (neededCalls > unusedCalls ? neededCalls - unusedCalls : 0n),
      byte_count: grant.byte_count + (want.byte_count > unusedBytes ? want.byte_count - unusedBytes : 0n),
      share_calls: want.calls, share_bytes: want.byte_count,
    };
    return true;
  };
  const raise = demand => {
    const before = grant;
    if (!issue(demand)) {
      emit({tag: 'WindowRefused', values: [epoch, demand.head_bytes, max]});
    } else if (Object.keys(grant).some(key => grant[key] !== before[key])) {
      emit({tag: 'Credit', values: [epoch, grant]});
    }
  };
  return bytes => {
    const frame = rt.Frame.decode(new Uint8Array(bytes.buffer, bytes.byteOffset, bytes.byteLength));
    if (!grant) {
      assert.equal(frame.tag, 'Hello');
      const [credential, wants, demand] = frame.values;
      assert.equal(credential.tag, 'Some');
      assert.equal(credential.value.length, 16);
      assert.deepEqual(wants, rt.want);
      grant = {calls: 0n, byte_count: 0n, share_calls: 0, share_bytes: 0n};
      const accepted = issue(demand);
      const subject = createHash('sha256').update('hirsel.example.credential.v1')
        .update(credential.value).digest().subarray(0, 16);
      const { digest, target, n_place } = rt.identity;
      emit({ tag: 'Welcome', values: [
        { issuer: 2, subject }, epoch, grant, frameMax, budget, digest, target, n_place, now, retention,
      ] });
      for (let slot = 0; slot < wants.length; slot++) {
        emit({ tag: 'Placed', value: { tag: 'Ready', value: slot } });
      }
      if (!accepted) raise(demand);
      return;
    }
    if (frame.tag === 'Window') {
      const [seen, demand, calls, size] = frame.values;
      assert.equal(seen, epoch);
      assert(calls >= spentCalls && calls <= grant.calls && size >= spentBytes && size <= grant.byte_count);
      spentCalls = calls;
      spentBytes = size;
      raise(demand);
      return;
    }
    assert.equal(frame.tag, 'Call');
    const [calls, local] = frame.values;
    assert(calls.length > 0 && calls.length <= 256 && local.length === 0);
    spentCalls += BigInt(calls.length);
    spentBytes += BigInt(bytes.byteLength - 12);
    assert(spentCalls <= grant.calls && spentBytes <= grant.byte_count);
    const outcomes = [];
    for (const {stream, p, slot, deadline_ms, arg} of calls) {
      assert.equal(slot, 0);
      assert(deadline_ms > 0 && deadline_ms <= 30_000);
      assert(stream.t >= now && stream.t < now + 300_000n);
      const { from_id, to_id, amount } = rt.Args0.decode(arg);
      assert(from_id !== to_id && amount === 1n);
      const key = `${stream.t}:${stream.n}`;
      const lane = lanes.get(key);
      const duplicate = lane !== undefined && p === lane.p;
      if (duplicate) {
        assert.deepEqual(arg, lane.arg);
      } else {
        assert.equal(p, lane === undefined ? 0n : lane.p + 1n);
        lanes.set(key, { p, arg });
      }
      version = versions ? version : version + BigInt(!duplicate);
      outcomes.push({ stream, p, outcome: { tag: 'Returned', value: rt.transferOk } });
    }
    if (versions) version = versions.shift();
    assert.equal(typeof version, 'bigint');
    emit({ tag: 'Batch', values: [version, [], [], outcomes, []] });
    raise(want);
  };
}

export function checkExchange(rt, exchange) {
  const incoming = exchange.flatMap(step => step.in);
  const parse = raw => rt.Frame.decode(Buffer.from(raw, 'hex'));
  const welcome = parse(incoming[0]);
  assert.equal(welcome.tag, 'Welcome');
  const [, epoch, , frameMax, budget, , , , now, retention] = welcome.values;
  const versions = exchange.slice(1).map(step => {
    const batches = step.in.map(parse).filter(frame => frame.tag === 'Batch');
    assert.equal(batches.length, 1);
    return batches[0].values[0];
  });
  let actual = [];
  const handle = nullSession(rt, bytes => actual.push(recordedBytes(bytes)), {
    epoch, frameMax, budget, now, retention, versions,
  });
  const data = rows => rows.filter(raw => parse(raw).tag !== 'Credit');
  for (const step of exchange) {
    actual = [];
    handle(Buffer.from(step.out, 'hex'));
    assert.deepEqual(data(actual), data(step.in), 'null peer differs from the captured Place exchange');
  }
  assert.equal(versions.length, 0);
  return { frameMax, budget, retention };
}

export function inProcessSocket(rt, limits, _url, protocol) {
  assert.equal(protocol, 'hirsel.5');
  let closed = false;
  const socket = {
    bufferedAmount: 0,
    send(bytes) {
      queueMicrotask(() => { if (!closed) handle(bytes); });
    },
    close() { closed = true; },
  };
  const handle = nullSession(rt, data => { if (!closed) socket.onmessage?.({ data }); }, limits);
  queueMicrotask(() => { if (!closed) socket.onopen?.(); });
  return socket;
}
