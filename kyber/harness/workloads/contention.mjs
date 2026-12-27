import assert from 'node:assert/strict';

export function contention(t) {
  const steps = new Uint32Array(t.writers);
  const sent = new Uint32Array(10001), seen = new Uint32Array(10001);
  const owners = new Set();
  let behind = 0;
  return {
    send(s) {
      const w = s.writer;
      const id = w + 1 + (steps[w]++ % Math.floor(10000 / t.writers)) * t.writers;
      if (seen[id] === sent[id]) ++behind;
      return ['bump_watched_item', {owner:(id-1)%1000, id}, w, ++sent[id]];
    },
    observe(owner, rows, at, refill) {
      assert.equal(rows.length, 10);
      let changed = false;
      for (const [i,{id,val}] of rows.entries()) {
        assert.equal(id, owner + 1 + 1000*i);
        assert(Number.isSafeInteger(val) && val >= seen[id] && val <= sent[id], 'impossible owner value');
        if (val !== seen[id]) {
          changed = true;
          if (val === sent[id]) --behind;
          seen[id] = val;
        }
      }
      // An SDK Reset invalidates all handles, including untouched owners.
      // An unchanged Complete is restoration traffic and earns no credit.
      assert(!owners.has(owner) || changed || refill, 'repeated owner snapshot');
      owners.add(owner);
      return changed;
    },
    get ready() { return !t.queries || (owners.size === t.queries && !behind); },
    finish() { assert(this.ready, 'owner subscriptions did not converge'); },
  };
}
