import assert from 'node:assert/strict';

export const players = () => Array.from({length:5000}, (_,i) =>
  ({id:i+1, name:'player-'+(i+1), league:7, score:5000-i}));

export function wire(t) {
  const rename = t.op === 'rename';
  let step = 0, observed = -1, pending;
  return {
    send(s) {
      ++step;
      pending = s;
      return rename ? ['rename_player', {id:1, name:'player-'+(step+1)}, 0, 1]
        : ['set_score', {id:step, score:0}, 0, step];
    },
    observe(key, rows, at) {
      assert.equal(key, 0);
      assert.equal(++observed, step, 'repeated wire result');
      assert.equal(rows.length, t.size);
      for (const [i,row] of rows.entries()) {
        const id = i + 1 + (rename ? 0 : step);
        assert.equal(row.id, id);
        assert.equal(row.score, 5001-id);
        assert.equal(row.name, 'player-'+(rename && i === 0 ? step+1 : id));
      }
      if (pending) pending.seen = at;
    },
    get ready() { return observed === step; },
  };
}
