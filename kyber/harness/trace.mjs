// The same deterministic state machine consumes live callbacks and, in a fresh
// process with no SDK, the ordered sequence of raw inputs. No recorded credits.
import assert from 'node:assert/strict';
import { seeds, seedReceipt } from './seed.mjs';
import { phases } from './plan.mjs';
import { leaderboard } from './workloads/leaderboard.mjs';
import { rooms } from './workloads/rooms.mjs';
import { wire } from './workloads/wire.mjs';
import { overhead } from './workloads/overhead.mjs';
import { contention } from './workloads/contention.mjs';

export function trace(t, c) {
  const oracle = ({rooms, wire_bandwidth:wire, unwatched_overhead:overhead, contention}[t.workload] ?? leaderboard)(t);
  const plan = phases(t,c), results = [], pending = new Map(), busy = new Set();
  const restoring = new Set();
  const ready = () => !restoring.size && oracle.ready;
  const concurrent = t.workload === 'contention';
  const receipts = Array.from(seeds(t), ([entry,input])=>seedReceipt(entry,input));
  let seeded = 0, lastEnd = 0, lastReply = 0;
  let last = 0, lastSnapshot = 0, phase, seq = 0, slot, counts, ended = false, draining = false;
  function apply(event, live = false) {
    const {type, at, writer, key} = event;
    assert(!ended && Number.isFinite(at) && at >= last, 'invalid event order or clock');
    last = at;
    if (type === 'seed') {
      assert.deepEqual(event.receipt,receipts[seeded++],'wrong seed batch or reply count');
      return;
    }
    assert.equal(seeded,receipts.length,'incomplete dataset');
    switch (type) {
      case 'gap': {
        // A fenced live value can be superseded before reaching the socket.
        // Count no delivery here. Require every invalidated handle to refill.
        assert(phase && (concurrent || (t.rates && phase.rate)),'unexpected observer gap');
        assert.match(event.after,/^[0-9]+$/);
        assert(Array.isArray(event.keys) && (event.keys.length || restoring.size) && new Set(event.keys).size === event.keys.length);
        for (const id of event.keys) {
          assert(Number.isInteger(id) && id >= 0 && id < t.queries);
          restoring.add(id);
        }
        assert.equal(restoring.size,t.queries,'incomplete session invalidation');
        phase.gaps++;
        break;
      }
      case 'snapshot': {
        assert(Number.isInteger(key) && key >= 0 && key < t.queries, 'unexpected subscription');
        const refill = restoring.delete(key);
        if (refill) assert.equal(event.complete,true,'missing Complete after observer gap');
        const changed = oracle.observe(key,event.rows,at,refill);
        lastSnapshot = at;
        if (phase && changed !== false) phase.deliveries++;
        if (phase && changed === false) phase.unchanged_refills++;
        break;
      }
      case 'begin':
        assert(!phase && ready(), 'missing initial or converged results');
        assert.equal(event.index, results.length);
        phase = { ...plan[results.length], start:at, samples:[], deliveries:0, gaps:0, unchanged_refills:0, backpressure:0, late:0 };
        assert(phase.kind, 'extra phase');
        if (phase.rate) assert(at >= lastEnd + (t.rates ? 200 : 100),'missing inter-rate pause');
        if (phase.kind === 'wire') phase.before = counters(event);
        slot = 0;
        counts = Array(t.writers).fill(0);
        draining = false;
        break;
      case 'send':
      case 'skip': {
        assert(phase && !draining);
        if (phase.count) assert(slot < phase.count, 'too many slots');
        if (phase.rate) {
          const due = phase.start + slot * 1000 / phase.rate;
          assert(at >= due, 'early slot');
          const reason = pending.size >= (t.maxPending ?? 64) ? 'backpressure'
            : at >= due + Math.max(1,1000/phase.rate) ? 'late' : null;
          if (reason) {
            assert.equal(type, 'skip');
            assert.equal(event.reason, reason);
            phase[reason]++;
            ++slot;
            break;
          }
        } else if (concurrent) {
          assert(!busy.has(writer), 'overlapping contention writes');
          if (phase.kind === 'warmup') assert(counts[writer] < 10);
        } else {
          assert(!pending.size && ready(), 'missing previous delivery');
          if (phase.pause) assert(at >= Math.max(phase.start,lastReply,lastSnapshot) + phase.pause,
            'missing isolated pause');
          if ((t.op || t.workload === 'rooms') && slot)
            assert(at >= Math.max(lastReply,lastSnapshot) + 20,'missing inter-write pause');
        }
        if (phase.ms && !phase.rate) assert(at < phase.start + phase.ms, 'send after deadline');
        assert.equal(type, 'send');
        assert.equal(event.seq, ++seq);
        const s = {kind:phase.kind, sent:at, writer, seen:null};
        const [entry, input, connection, reply] = oracle.send(s, slot++);
        if (live) Object.assign(event, {entry,input,writer:connection});
        assert.deepEqual([event.entry,event.input,event.writer], [entry,input,connection], 'wrong mutation');
        assert(Number.isInteger(connection) && connection >= 0 && connection < t.writers);
        counts[connection]++;
        busy.add(connection);
        pending.set(seq, {s, reply, connection});
        phase.samples.push(s);
        break;
      }
      case 'ack': {
        const item = pending.get(event.seq);
        assert(item, 'missing send or duplicate reply');
        assert.equal(event.value, item.reply, 'wrong write result');
        item.s.ack = lastReply = at;
        pending.delete(event.seq);
        busy.delete(item.connection);
        oracle.ack?.();
        if (t.rates && !phase.rate && ready()) oracle.drain();
        break;
      }
      case 'drain':
        assert(phase && !pending.size && !draining);
        draining = true;
        phase.drained = at;
        break;
      case 'end':
        assert(phase && draining && phase.samples.length && ready(), 'incomplete trial');
        if (phase.count) assert.equal(slot, phase.count, 'missing slots');
        if (phase.ms && !phase.rate) assert(phase.drained >= phase.start + phase.ms, 'short timed run');
        if (concurrent) {
          assert(counts.every(n => phase.kind === 'warmup' ? n === 10 : n > 0), 'inactive writer');
          if (t.queries && phase.kind === 'concurrent') assert(phase.deliveries > 0);
        }
        if (oracle.needsQuiet) assert(at >= Math.max(phase.drained,lastSnapshot) + 250, 'missing quiet drain');
        oracle.drain?.();
        if (t.rates || ['rename','wire'].includes(phase.kind)) {
          assert(phase.samples.at(-1).seen != null, 'missing final delivery');
          if (!phase.rate) assert(phase.samples.every(s => s.seen != null), 'missing isolated result');
        }
        if (phase.kind === 'wire') {
          const after = counters(event);
          phase.tcp = after.tcp - phase.before.tcp;
          phase.ws = after.ws - phase.before.ws;
          assert(phase.tcp > 0 && phase.ws > 0, 'missing wire bytes');
        }
        phase.duration = Math.max(phase.ms ?? 0, (concurrent ? phase.drained : at) - phase.start);
        lastEnd = at;
        results.push(phase);
        phase = undefined;
        break;
      case 'finish':
        assert(!phase && results.length === plan.length && ready(), 'incomplete trial');
        assert(at >= lastEnd + (t.rates ? 200 : 250),'missing final settle');
        ended = true;
        return {results, reordered:oracle.finish?.() ?? 0};
      default: assert.fail('unknown trace event ' + type);
    }
  }
  return {
    apply, plan,
    get ready() { return ready(); },
    get pending() { return pending.size; },
    get quietUntil() { return oracle.needsQuiet ? Math.max(lastSnapshot, phase.drained) + 250 : 0; },
  };
}

function counters({bytes}) {
  assert.equal(bytes.sockets, 1, 'observer socket changed');
  for (const n of [bytes.tcp,bytes.ws]) assert(Number.isSafeInteger(n) && n > 0);
  return bytes;
}
