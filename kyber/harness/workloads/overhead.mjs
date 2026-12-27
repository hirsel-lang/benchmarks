import { roomOracle } from '../oracle-rooms.mjs';

export function overhead(t) {
  const oracle = t.queries ? roomOracle() : null;
  return {
    send(s, slot) {
      const val = slot + ({warmup:1, isolated:1001, scheduled:10000})[s.kind];
      const id = val % 1000 + 1;
      return ['update_unwatched', { id, val }, 0, id];
    },
    observe(room, rows) { oracle.observe(room, rows); },
    get ready() { return !oracle || oracle.ready; },
    finish() { oracle?.finish(); },
  };
}
