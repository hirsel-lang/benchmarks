import assert from 'node:assert/strict';
import { initialScores, writeForVersion, verifyBoard, createConcurrentVerifier } from '../oracle-leaderboard.mjs';

export const scores = () => initialScores().map(r => ({ ...r, league: 7, name: 'player-' + r.id }));

export function leaderboard(t) {
  const oracle = t.writers > 1 ? createConcurrentVerifier() : null;
  let sent = 0, latest = -1, prefix = 0, lastRows, lastPrefix, lastAt, lastPick;
  const samples = [null];
  function credit(v, at) {
    if (v !== null && v > 0) {
      assert.equal(samples[v].seen,null,'double credit');
      assert(at >= samples[v].sent,'result predates its send');
      samples[v].seen = at;
    }
  }
  return {
    send(s) {
      samples.push(s);
      const input = writeForVersion(++sent);
      return ['set_score', input, input.id % t.writers, input.id];
    },
    ack() { while (samples[prefix+1]?.ack != null) ++prefix; },
    observe(key, rows, at) {
      assert.equal(key, 0);
      const exact = verifyBoard(rows);
      if (!lastRows) assert.equal(exact, 0, 'wrong initial leaderboard');
      for (const row of rows) assert.equal(row.name, 'player-' + row.id);
      if (!oracle) {
        assert(exact !== null && exact > latest && exact <= sent, 'invalid, repeated or stale top ten');
        credit(exact, at);
      } else {
        const checked = oracle.verify(rows, sent, prefix, false);
        assert(checked, 'impossible concurrent top ten');
        lastPick = checked.v;
        credit(lastPick, at);
      }
      lastAt = at;
      lastRows = rows;
      lastPrefix = prefix;
      latest = exact;
    },
    get ready() { return latest === sent; },
    get needsQuiet() {
      return oracle && sent > oracle.settled + 1 && (lastPrefix !== sent || sent % 3 === 0);
    },
    drain() {
      assert.equal(prefix, sent, 'missing mutation replies');
      assert.equal(latest, sent, 'final board mismatch');
      if (oracle && oracle.settled !== sent) {
        const checked = oracle.verify(lastRows, sent, prefix, true);
        assert.equal(checked?.settled, sent, 'concurrent writers did not converge');
        // Rechecking the same board at drain is not a second arrival. When
        // the final demotion was ambiguous in flight, attribute its actual
        // arrival to the final write instead of crediting two versions.
        if (samples[sent].seen === null) {
          if (lastPick) samples[lastPick].seen = null;
          credit(sent, lastAt);
        }
      }
      assert(samples[sent].seen != null, 'final write was not delivered');
    },
    finish() { assert.equal(latest, sent); return oracle?.reorderedCount ?? 0; },
  };
}
