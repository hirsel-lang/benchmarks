import assert from 'node:assert/strict';
import { createConnection } from 'node:net';
import { concurrencies } from './plan.mjs';

// Nearest-rank percentiles and fixed-frame sampling as in Kyber (LICENSE-kyber).
export function percentiles(values) {
  assert(values.length && values.every(Number.isFinite), 'empty or nonfinite distribution');
  const sorted = values.toSorted((a,b) => a-b);
  const at = p => sorted[Math.ceil(sorted.length*p)-1];
  return {min:sorted[0], p50:at(.5), p95:at(.95), p99:at(.99), max:at(1)};
}
export function freshFrames(samples, start, seconds) {
  const frames = new Set();
  for (const {seen} of samples)
    if (seen != null && seen >= start && seen < start+seconds*1000)
      frames.add(Math.floor((seen-start)*60/1000));
  return frames.size;
}
export function highestMeeting(cells, threshold) {
  const rates = Object.keys(cells);
  const best = rates.findLast(r => cells[r].delivered_pct >= threshold);
  const prefix = !best ? '< ' : best === rates.at(-1) && threshold === 50 ? '> ' : '';
  return prefix + Number(best ?? rates[0]).toLocaleString('en-US') + '/s';
}
export async function probe(url) {
  const samples = [];
  for (let i=0; i<50; i++) {
    await new Promise((resolve,reject) => {
      const start = performance.now();
      const socket = createConnection({host:url.hostname, port:url.port || (url.protocol==='wss:' ? 443 : 80)});
      socket.once('error', reject).setTimeout(5000, () => socket.destroy(new Error('TCP probe timeout')));
      socket.once('connect', () => {
        samples.push(performance.now()-start);
        socket.destroy();
        resolve();
      });
    });
  }
  return samples;
}
const sum = (arr,fn) => arr.reduce((n,x) => n+fn(x),0);
const samples = group => group.flatMap(p => p.samples);
const throughput = group => sum(group,p=>p.samples.length)*1000/sum(group,p=>p.duration);
const replies = group => percentiles(samples(group).map(s=>s.ack-s.sent));

function boardCell(group) {
  const rows = samples(group);
  const delivered = rows.filter(s=>s.seen != null);
  const offered = sum(group,p=>p.count ?? p.samples.length);
  const gaps = [];
  for (const p of group) {
    const times = p.samples.filter(s=>s.seen != null).map(s=>s.seen).sort((a,b)=>a-b);
    for (let i=1; i<times.length; i++) gaps.push(times[i]-times[i-1]);
  }
  const stats = {
    offered, writes:rows.length, writes_sent:rows.length, delivered:delivered.length,
    delivered_pct:100*delivered.length/offered, updates_per_sec:1000*delivered.length/sum(group,p=>p.duration),
    skipped_backpressure:sum(group,p=>p.backpressure), skipped_late:sum(group,p=>p.late),
    coalesced_or_uncredited:rows.length-delivered.length, dropped_slots:offered-rows.length,
    snapshots:sum(group,p=>p.deliveries), observer_gaps:sum(group,p=>p.gaps),
    from_send_ms:percentiles(delivered.map(s=>s.seen-s.sent)),
    write_reply_ms:replies(group), reply_to_board_ms:percentiles(delivered.map(s=>s.seen-s.ack)),
    median_gap_ms:gaps.length ? percentiles(gaps).p50 : null,
  };
  if (group[0].rate === 60) {
    const hit = sum(group,p=>freshFrames(p.samples,p.start,p.ms/1000));
    const seconds = sum(group,p=>p.ms)/1000;
    stats.hz60_intervals_hit_pct = 100*hit/(60*seconds);
    stats.hz60_updates_per_sec = hit/seconds;
  }
  return stats;
}

export function summarize(c, runs) {
  let cells = 0;
  function select(name, kind, filter = () => true) {
    const group = runs.filter(r=>r.t.workload === name && filter(r.t))
      .flatMap(r=>r.results.filter(p=>p.kind === kind));
    assert(group.length, 'missing ' + name + ' ' + kind);
    ++cells;
    return group;
  }
  function board(name, writers) {
    const pick = t=>t.writers === writers;
    const scheduled = Object.fromEntries(Object.entries(Object.groupBy(select(name,'scheduled',pick),p=>p.rate))
      .map(([rate,g])=>[rate,boardCell(g)]));
    cells += Object.keys(scheduled).length-1;
    const isolated = boardCell(select(name,'isolated',pick));
    isolated.repeated_snapshots = isolated.snapshots-isolated.delivered;
    const result = {
      rounds:name === 'leaderboard' ? c.rounds : c.control_rounds, players:1000, writers,
      reordered_snapshots_verified:sum(runs.filter(r=>r.t.workload === name && pick(r.t)),r=>r.reordered),
      isolated, scheduled,
      delivery_ceilings:Object.fromEntries([99,95,50].map(n=>['gte_'+n+'_pct_rate',highestMeeting(scheduled,n)])),
    };
    if (c.include_serial) result.serial = boardCell(select(name,'serial',pick));
    return result;
  }
  const groups = select('rooms','rename'), renames = samples(groups);
  const rounds = c.control_rounds;
  const workloads = {
    leaderboard:board('leaderboard',1),
    rooms:{rounds:c.rounds,rooms:1000,messages_per_room:30,affected_rooms_per_rename:3,reader_sessions:1,
      writes:renames.length,extra_snapshots:0,unaffected_room_spurious_updates:0,
      from_send_ms:percentiles(renames.map(s=>s.seen-s.sent)),write_reply_ms:replies(groups),
      reply_to_last_room_ms:percentiles(renames.map(s=>s.seen-s.ack))},
    multiwriter:board('multiwriter',8),
    saturation:{rounds,max_pending:256},
    wire_bandwidth:{rounds,players:5000,cells:{}},
    unwatched_overhead:{rounds,arms:{pg_plain_replica:null,pg_plain_logical:null},
      postgres_only_scope_note:'plain-replica and plain-logical are PostgreSQL WAL controls. Hirsel measures idle and watched Store writes.'},
    contention:{rounds,concurrencies,arms:{pg_notify_trigger:null},
      postgres_only_scope_note:'pg_notify_trigger measures the PostgreSQL PreCommit_Notify lock. Hirsel has no LISTEN/NOTIFY lock.'},
  };
  for (const w of [1,8]) {
    const {scheduled,...detail} = board('saturation',w);
    workloads.saturation['writers_'+w] = scheduled;
    workloads.saturation['controls_'+w] = detail;
  }
  for (const cell of ['demote:20','demote:100','demote:1000','rename:1000']) {
    const g = select('wire_bandwidth','wire', t=>t.op+':'+t.size === cell), rows = samples(g);
    workloads.wire_bandwidth.cells[cell] = {writes:rows.length,repeats:0,
      tcp_bytes_per_change:sum(g,p=>p.tcp)/rows.length, ws_payload_bytes_per_change:sum(g,p=>p.ws)/rows.length,
      from_send_p50_ms:percentiles(rows.map(s=>s.seen-s.sent)).p50};
  }
  for (const queries of [0,1000]) {
    const pick = t=>t.queries === queries;
    const iso = replies(select('unwatched_overhead','isolated',pick));
    const g = select('unwatched_overhead','scheduled',pick);
    workloads.unwatched_overhead.arms[queries?'hirsel-1000':'hirsel-idle'] = {
      active_queries:queries,spurious_notifications:0,isolated_p50_ms:iso.p50,isolated_p95_ms:iso.p95,
      sustained_writes_per_sec:throughput(g),sustained_p50_ms:replies(g).p50,offered:sum(g,p=>p.count),
      writes_sent:sum(g,p=>p.samples.length),skipped_late:sum(g,p=>p.late),skipped_backpressure:sum(g,p=>p.backpressure)};
    const arm = workloads.contention.arms[queries?'hirsel-1000':'hirsel-plain'] = {};
    for (const w of concurrencies) {
      const runs = select('contention','concurrent',t=>pick(t)&&t.writers===w);
      const latency = replies(runs);
      arm[w] = {writes_per_sec:throughput(runs),commit_p50_ms:latency.p50,commit_p95_ms:latency.p95,
        active_queries:queries,deliveries:sum(runs,p=>p.deliveries),
        observer_gaps:sum(runs,p=>p.gaps),unchanged_refills:sum(runs,p=>p.unchanged_refills)};
    }
  }
  return {workloads,cells};
}
