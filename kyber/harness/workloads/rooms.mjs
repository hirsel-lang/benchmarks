import { roomOracle } from '../oracle-rooms.mjs';

export function rooms() {
  const oracle = roomOracle();
  let step = 0, pending;
  return {
    send(s) {
      const input = s.kind === 'unseen' ? {id: 10000, name:'unseen'}
        : {id: step * 7919 % 10000, name: 'renamed-' + step++};
      oracle.rename(input);
      pending = s;
      return ['rename_author', input, 0, input.id];
    },
    observe(room, rows, at) {
      oracle.observe(room, rows);
      if (pending && oracle.ready) pending.seen = at;
    },
    get ready() { return oracle.ready; },
    finish() { oracle.finish(); },
  };
}
