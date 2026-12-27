import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

export const pin = '57afb854e19bf804e16a1bd00e59c75474cf68cb';
export const configs = { local_functional: 'local', self_hosted_paired: 'self-hosted-paired', hosted: 'hosted' };
export const concurrencies = [1, 8, 32, 64];
export function config(tier) {
  assert(Object.hasOwn(configs, tier), 'invalid evidence tier');
  return JSON.parse(readFileSync(new URL('../config/' + configs[tier] + '.json', import.meta.url)));
}
export function checkConfig(c) {
  const standard = config(c.evidence_tier);
  assert.equal(typeof c.include_serial, 'boolean');
  standard.include_serial = c.include_serial;
  // Custom sweeps are functional evidence only.
  if (c.evidence_tier === 'local_functional') {
    for (const [section, key] of [['leaderboard','rates'], ['multiwriter','rates'],
      ['saturation','rates_1'], ['saturation','rates_8']]) {
      const rates = c[section][key];
      assert(rates.length && rates.every((r,i) => Number.isSafeInteger(r) && r > (rates[i-1] ?? 0)
        && Number.isSafeInteger(r * standard.seconds)), 'invalid scheduled rates');
      if (section === 'leaderboard') assert(rates.includes(60), 'missing 60 Hz');
      standard[section][key] = rates;
    }
  }
  assert.deepEqual(c, standard, 'incomplete or inconsistent benchmark configuration');
}

const rotate = (items, n) => items.slice(n % items.length).concat(items.slice(0, n % items.length));
function order(rates, round) {
  if (round === 1) return rates.toReversed();
  const permutation = rates.length === 6 ? [,,[1,3,0,5,4,2],[4,0,5,2,1,3],[3,2,4,1,0,5]][round]
    : rates.length === 4 && round === 2 ? [1,3,0,2] : null;
  return permutation ? permutation.map(i => rates[i]) : rotate(rates, round);
}

export function* trials(c) {
  checkConfig(c);
  for (const workload of ['leaderboard', 'rooms', 'multiwriter', 'saturation', 'wire_bandwidth',
    'unwatched_overhead', 'contention']) {
    const rounds = ['leaderboard','rooms'].includes(workload) ? c.rounds : c.control_rounds;
    for (let round = 0; round < rounds; ++round) {
      const base = { workload, round, place: 'rooms', writers: 1, queries: 1000,
        route: c.evidence_tier === 'local_functional' ? 'direct-loopback' : 'configured-endpoint' };
      if (workload === 'rooms') yield base;
      else if (workload === 'wire_bandwidth') {
        for (const [op,size] of rotate([['demote',20],['demote',100],['demote',1000],['rename',1000]],round))
          yield { ...base, place: 'leaderboard', queries: 1, op, size };
      } else if (workload === 'unwatched_overhead' || workload === 'contention') {
        const contention = workload === 'contention';
        for (const queries of rotate([0,1000], round))
          for (const writers of contention ? rotate(concurrencies,round) : [1])
            yield { ...base, writers, queries,
              arm: queries ? 'hirsel-1000' : contention ? 'hirsel-plain' : 'hirsel-idle' };
      } else {
        const ramp = workload === 'saturation';
        for (const writers of ramp ? [1,8] : [workload === 'leaderboard' ? 1 : 8]) {
          const section = c[workload];
          yield { ...base, place: 'leaderboard', queries: 1, writers, isolated: section.isolated,
            rates: order(section[ramp ? 'rates_' + writers : 'rates'], round), maxPending: ramp ? 256 : 64 };
        }
      }
    }
  }
}

export function phases(t, c) {
  const counted = (kind, count, pause = 0) => ({ kind, count, pause });
  const paced = rate => ({ kind: 'scheduled', rate, count: c.seconds * rate, ms: c.seconds * 1000 });
  switch (t.workload) {
    case 'rooms': return [counted('unseen',1), counted('warmup',5), counted('rename',c.room_writes)];
    case 'wire_bandwidth': return [counted('warmup',5), counted('wire',c.wire_writes)];
    case 'unwatched_overhead': return [counted('warmup',20), counted('isolated',c.overhead_isolated,5), paced(1000)];
    case 'contention': return [counted('warmup',10*t.writers), {kind:'concurrent',ms:c.contention_ms}];
    default: return [counted('warmup',8), counted('isolated',t.isolated,20),
      ...(c.include_serial ? [{kind:'serial',ms:c.seconds*1000}] : []), ...t.rates.map(paced)];
  }
}
